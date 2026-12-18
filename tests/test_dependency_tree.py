"""子套件不得帶進追蹤套件：追蹤由呼叫端注入 callbacks。

讀 `uv.lock` 走各子套件的相依樹（不含 extras、不含開發相依）：

- `langfuse`、`opentelemetry-sdk` 不得出現在任何一個子套件的相依樹裡
- `opentelemetry-api` 只能經 `fastapi` 帶進來（FastAPI 0.143 起把它列為硬相依，
  那只有 API、沒有 SDK）；自家宣告或經其他套件帶進來都算違規

自家程式不 import 這些套件，由 `.importlinter` 的 no-tracing-deps 契約守。
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("dev-chat", "dev-contracts", "dev-docflow", "dev-eval", "dev-graphdoc", "dev-infra", "dev-ingest", "dev-manifest", "dev-prompts", "dev-record", "dev-trace")
NEVER = {"langfuse", "opentelemetry-sdk"}
ONLY_VIA = {"opentelemetry-api": {"fastapi"}}


def _lock() -> dict[str, list[str]]:
    data = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    graph: dict[str, list[str]] = {}
    for pkg in data["package"]:
        deps = [d["name"] for d in pkg.get("dependencies", [])]
        graph[pkg["name"]] = deps
    return graph


def _parents(root: str, graph: dict[str, list[str]]) -> dict[str, set[str]]:
    """root 的相依樹裡，每個套件 → 直接帶進它的那些套件。"""
    parents: dict[str, set[str]] = {}
    stack = [root]
    seen = {root}
    while stack:
        current = stack.pop()
        for dep in graph.get(current, []):
            parents.setdefault(dep, set()).add(current)
            if dep not in seen:
                seen.add(dep)
                stack.append(dep)
    return parents


@pytest.mark.parametrize("package", PACKAGES)
def test_no_tracing_sdk_in_dependency_tree(package: str) -> None:
    graph = _lock()
    assert package in graph, f"uv.lock 裡沒有 {package}"
    parents = _parents(package, graph)
    assert not NEVER & parents.keys(), f"{package} 的相依樹帶進了 {sorted(NEVER & parents.keys())}"
    for name, allowed in ONLY_VIA.items():
        via = parents.get(name, set())
        assert via <= allowed, f"{package} 經 {sorted(via - allowed)} 帶進了 {name}（只允許經 {sorted(allowed)}）"
