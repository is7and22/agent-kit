"""防膨脹守衛：分層有排、單檔行數上限、模組層級沒有可變全域。

失敗訊息要讓人知道該怎麼改，不只是哪裡錯。
"""
from __future__ import annotations

import ast
import configparser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "graphdoc" / "dev" / "graphdoc"
MAX_LINES = 400


def _sources(pkg: Path) -> list[Path]:
    """套件底下所有 .py，含子套件。"""
    return sorted(p for p in pkg.rglob("*.py") if "__pycache__" not in p.parts)


def _modules() -> list[Path]:
    return [p for p in _sources(PKG) if p.name != "__init__.py"]


def _layered_modules(importlinter: Path) -> set[str]:
    parser = configparser.ConfigParser()
    parser.read(importlinter, encoding="utf-8")
    layers = parser["importlinter:contract:graphdoc-layers"]["layers"]
    return {name.strip() for line in layers.splitlines() for name in line.split("|") if name.strip()}


def layer_violations(pkg: Path, importlinter: Path) -> list[str]:
    layered = _layered_modules(importlinter)
    out = []
    for p in _sources(pkg):
        rel = p.relative_to(pkg)
        top = rel.parts[0] if len(rel.parts) > 1 else p.stem   # 子套件以頂層名排分層
        if p.name != "__init__.py" or len(rel.parts) > 1:
            if top not in layered:
                out.append(f"{rel}：沒排進 .importlinter 的 graphdoc-layers，先決定它在哪一層")
    return out


def line_violations(pkg: Path, limit: int = MAX_LINES) -> list[str]:
    out = []
    for path in _sources(pkg):
        n = len(path.read_text(encoding="utf-8").splitlines())
        if n > limit:
            out.append(f"{path.relative_to(pkg)}：{n} 行，超過 {limit} 行上限，拆成兩個模組並各自排進分層")
    return out


_MUTABLE_CALLS = {"list", "dict", "set", "defaultdict", "OrderedDict", "Counter", "deque"}


def _is_mutable(node: ast.expr | None) -> bool:
    if isinstance(node, ast.Tuple):   # A, B = [], []
        return any(_is_mutable(e) for e in node.elts)
    if isinstance(node, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        return name in _MUTABLE_CALLS
    return False


def mutable_global_violations(pkg: Path) -> list[str]:
    out = []
    for path in _sources(pkg):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for stmt in tree.body:
            value = stmt.value if isinstance(stmt, (ast.Assign, ast.AnnAssign)) else None
            if _is_mutable(value):
                out.append(f"{path.relative_to(pkg)}:{stmt.lineno}：模組層級的可變全域（list／dict／set），"
                           "改成 tuple／frozenset／MappingProxyType，或收進函式")
    return out


def test_every_module_is_layered() -> None:
    assert _modules(), "找不到 dev.graphdoc 的模組"
    assert layer_violations(PKG, ROOT / ".importlinter") == []


def test_no_file_over_line_limit() -> None:
    assert line_violations(PKG) == []


def test_no_module_level_mutable_globals() -> None:
    assert mutable_global_violations(PKG) == []


# 守衛本身會紅：造一個違規的套件目錄，確認三條都抓得到


def test_guards_catch_violations(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "text.py").write_text("X = 1\n" * (MAX_LINES + 1), encoding="utf-8")
    (pkg / "stray.py").write_text("CACHE = []\nA, B = (), set()\n", encoding="utf-8")
    (pkg / "sub").mkdir()
    (pkg / "sub" / "__init__.py").write_text("", encoding="utf-8")
    importlinter = tmp_path / ".importlinter"
    importlinter.write_text(
        "[importlinter:contract:graphdoc-layers]\nlayers =\n    text\n", encoding="utf-8")

    assert layer_violations(pkg, importlinter) == [
        "stray.py：沒排進 .importlinter 的 graphdoc-layers，先決定它在哪一層",
        "sub/__init__.py：沒排進 .importlinter 的 graphdoc-layers，先決定它在哪一層"]
    assert line_violations(pkg) == ["text.py：401 行，超過 400 行上限，拆成兩個模組並各自排進分層"]
    msg = "：模組層級的可變全域（list／dict／set），改成 tuple／frozenset／MappingProxyType，或收進函式"
    assert mutable_global_violations(pkg) == [f"stray.py:1{msg}", f"stray.py:2{msg}"]
