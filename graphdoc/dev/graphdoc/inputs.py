"""agent 的輸入指紋：哪些內容改了可能影響 agent 的行為，合成一個字串。

印證檔拿它判斷過期：指紋沒變，代表上次測試跑的就是現在這個 agent，中間多了幾個 commit 不重要。

| 類 | 收什麼 | 鍵 |
|---|---|---|
| `modules` | 建圖 hook、圖上每個節點、工具、登記的提示詞與 slot 所在的模組，加上它們一路 import 到的項目模組 | 模組名 |
| `files` | 設定檔、登記的提示詞檔、標籤檔、設定檔 `extra_inputs` 列的檔 | 相對於設定檔的路徑 |
| `kit` | 上面那些模組用到的 `dev.*` 子套件，整個子套件一起算 | 子套件名 |

- import 讀原始碼的語法樹，函式裡面的 import 也算；不執行任何模組。用字串組出模組名的動態載入看不到，
  要列進 `extra_inputs`
- kit 記內容而不記版本號：各子套件的版本號固定不動，換了 tag 版本號也一樣，比版本號會漏
- `dev.graphdoc` 不算：它只產生文件，不影響 agent
- 第三方套件（裝在 site-packages 的）不算。要算就把鎖檔（例：`uv.lock`）列進 `extra_inputs`
- 鍵不含絕對路徑、內容不含時間、換行一律當 `\\n`：不同機器的 checkout 算出來相同
"""
from __future__ import annotations

import ast
import functools
import hashlib
import importlib.util
import sys
import sysconfig
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from dev.contracts.doc_config import GeneratorConfig
from dev.graphdoc.graphread import GraphNode
from dev.graphdoc.project import GraphDocProject
from dev.graphdoc.text import dump_json, fingerprint

_KIT = "dev"
_GENERATOR = "dev.graphdoc"
_INSTALLED = frozenset({"site-packages", "dist-packages"})


def _digest(content: bytes) -> str:
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()[:16]


def _modules_of(obj: Any) -> Iterator[str]:
    """物件是在哪些模組定義的。`partial` 連參數裡的函式一起看（LangGraph 把同步節點包成
    `partial(run_in_executor, None, 節點函式)`），工具看它包的函式，節點物件看類別。"""
    if isinstance(obj, functools.partial):
        for part in (obj.func, *obj.args, *obj.keywords.values()):
            if callable(part):
                yield from _modules_of(part)
        return
    for attr in ("func", "coroutine"):
        inner = getattr(obj, attr, None)  # 動態取值：LangChain 工具才有
        if callable(inner):
            yield from _modules_of(inner)
    yield getattr(obj, "__module__", None) or type(obj).__module__  # 動態取值：任意物件不一定有這個 dunder


def _roots(top: str) -> list[Path]:
    """最上層套件的目錄。命名空間套件可能有好幾個。"""
    loaded = getattr(sys.modules.get(top), "__path__", None)  # 動態取值：套件才有 __path__
    if loaded is None:
        try:
            spec = importlib.util.find_spec(top)   # 只找最上層的名字，不會執行模組
        except ValueError:   # 已載入而沒有 __spec__ 的模組（例：__main__）
            spec = None
        loaded = spec.submodule_search_locations if spec else None
    return [Path(p) for p in loaded or ()]


def _find(name: str) -> Path | None:
    """模組的原始碼檔。命名空間套件、內建模組、不存在的名字回 None。"""
    loaded = getattr(sys.modules.get(name), "__file__", None)  # 動態取值：內建模組沒有 __file__
    if loaded:
        return Path(loaded) if loaded.endswith(".py") else None
    top, *rest = name.split(".")
    if not rest:
        if top in sys.stdlib_module_names:
            return None
        try:
            spec = importlib.util.find_spec(top)
        except ValueError:
            return None
        return Path(spec.origin) if spec and spec.origin and spec.origin.endswith(".py") else None
    for root in _roots(top):
        base = root.joinpath(*rest)
        for path in (base / "__init__.py", base.with_suffix(".py")):
            if path.is_file():
                return path
    return None


def _imports(name: str, path: Path) -> Iterator[str]:
    """原始碼裡 import 的模組名。`from a import b` 的 b 可能是子模組，兩個都給。"""
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_bytes(), filename=name)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                base = ".".join([*parts[:len(parts) - node.level + 1], *([base] if base else [])])
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names if alias.name != "*")


def _with_parents(name: str) -> Iterator[str]:
    """`a.b.c` → `a`、`a.b`、`a.b.c`：import 子模組會先執行每一層的 `__init__`。"""
    parts = name.split(".")
    for i in range(1, len(parts) + 1):
        yield ".".join(parts[:i])


def _is_installed(path: Path) -> bool:
    """第三方套件或標準函式庫。"""
    stdlib = Path(sysconfig.get_paths()["stdlib"]).resolve()
    return bool(_INSTALLED.intersection(path.parts)) or path.resolve().is_relative_to(stdlib)


def _reach(seeds: Iterable[str], own: frozenset[str]) -> tuple[dict[str, Path], set[str]]:
    """從 `seeds` 沿 import 走：(項目的模組 → 檔案, 用到的 kit 子套件)。`own` 是項目自己的最上層
    套件：裝在 site-packages 裡也算。"""
    modules: dict[str, Path] = {}
    kit: set[str] = set()
    seen: set[str] = set()
    todo = [n for s in seeds for n in _with_parents(s)]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = _find(name)
        if path is None:
            continue
        top, _, rest = name.partition(".")
        if top == _KIT:
            part = f"{_KIT}.{rest.partition('.')[0]}"
            if part == _GENERATOR:
                continue
            kit.add(part)
        elif top not in own and _is_installed(path):
            continue
        else:
            modules[name] = path
        todo += [n for found in _imports(name, path) for n in _with_parents(found)]
    return modules, kit


def _files_under(path: Path) -> list[Path]:
    """目錄底下的每個檔，不含隱藏檔與 `__pycache__`。"""
    return sorted(p for p in path.rglob("*") if p.is_file() and p.suffix != ".pyc"
                  and not any(part == "__pycache__" or part.startswith(".") for part in p.relative_to(path).parts))


def kit_digest(part: str) -> str:
    """一個 kit 子套件的內容：程式與套件內的提示詞檔都算。"""
    found = _find(part)
    roots = [found.parent] if found and found.name == "__init__.py" else [
        d for r in _roots(_KIT) if (d := r / part.partition(".")[2]).is_dir()]
    content = {p.relative_to(r).as_posix(): _digest(p.read_bytes()) for r in roots for p in _files_under(r)}
    if found and not content:
        content = {found.name: _digest(found.read_bytes())}
    return fingerprint(dump_json(content))


def _file_digests(config: GeneratorConfig, config_path: Path) -> dict[str, str]:
    base = config_path.parent
    named = [config_path.name, *(f.path for f in config.prompt_files), *([config.node_labels] if config.node_labels else [])]
    found = {n: base / n for n in named}
    for extra in config.extra_inputs:
        path = base / extra
        if path.is_dir():
            inside = {f"{extra.rstrip('/')}/{p.relative_to(path).as_posix()}": p for p in _files_under(path)}
            if not inside:
                raise ValueError(f"extra_inputs 的 {extra!r} 是空目錄")
            found.update(inside)
        elif path.is_file():
            found[extra] = path
        else:
            raise FileNotFoundError(f"extra_inputs 的 {extra!r} 不存在（路徑相對於 {config_path.name}）")
    return {name: _digest(path.read_bytes()) for name, path in found.items()}


def agent_inputs(project: GraphDocProject, config: GeneratorConfig, nodes: Iterable[GraphNode],
                 tools: Iterable[Any]) -> dict[str, dict[str, str]]:
    """每一項輸入的內容雜湊。`nodes` 要給子圖每一層的節點。"""
    hook = next(_modules_of(project.build_agent))
    if _find(hook) is None:
        raise ValueError(f"{project.slug} 的 build_agent 在 {hook}，找不到原始碼，算不出輸入指紋")
    seeds = {hook, *(r.module for r in config.prompts), *(r.module for r in config.slots)}
    for obj in (project.build_agent, project.tools, project.llm_roles, *(n.fn for n in nodes), *tools):
        if obj is not None:
            seeds.update(_modules_of(obj))
    modules, kit = _reach(seeds, frozenset({hook.partition(".")[0]}))
    return {
        "modules": {name: _digest(path.read_bytes()) for name, path in modules.items()},
        "files": _file_digests(config, project.config_path),
        "kit": {part: kit_digest(part) for part in kit},
    }


def inputs_fingerprint(inputs: dict[str, dict[str, str]]) -> str:
    return fingerprint(dump_json(inputs))
