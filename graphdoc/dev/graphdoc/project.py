"""擴充點：項目怎麼把自己接進產生器。kit 不認得任何項目，差異一律從這裡進來。

項目在自己的程式裡建一個 `GraphDocProject`，命令列用 `模組:名稱` 指到它：

    graphdoc --project my_agent.docs:PROJECT --out docs/graph --check

| 欄位 | 誰提供 | 用途 |
|---|---|---|
| `build_agent` | 項目的 hook | 建圖。要的替身（假 LLM、記憶體 checkpointer）由 hook 自己給，kit 不寫死依賴名 |
| `config_path` | 項目的設定檔（TOML） | prompt、slot、需求文件、非節點檢查點、不變量檔位置 |
| `tools` | 項目的 hook | 這個 agent 的 tool 目錄，讀 `@domain_tool` 宣告與 args schema |
| `llm_roles` | 項目的 hook | 回傳 `LlmRoles`（或有 `roles()`、`spec(role)` 的物件） |
| `guardrail_policies` | 項目的登記表 | 護欄政策的 rail 與指法 |
| `invariant_checks` | 項目的登記表 | 自己的不變量檢查，與 kit 內建的合併 |
| `structure_rules` | 項目的結構規則 | 符合條件的節點都要實作某介面，見 `StructureRule` |
| `sections` | 項目的擴充段落 | 額外段落，資料進 facts JSON，也進 `--check` 比對 |
"""
from __future__ import annotations

import importlib
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dev.contracts.checkpoint import Checkpoint
from dev.contracts.doc_config import GeneratorConfig
from dev.contracts.guardrail import GuardrailPolicies
from dev.contracts.invariant import InvariantRegistry, InvariantSpec, parse_invariants


@dataclass(frozen=True)
class ExtraSection:
    """項目註冊的額外段落。

    `collect(agent)` 回傳可 JSON 序列化的資料，寫進 facts JSON 的 `extensions[key]`；
    `render(data)` 把那份資料轉成 markdown 行。render 只吃 facts 裡的資料，所以
    擴充改了，facts 與 markdown 都會變，`--check` 看得到。
    """

    key: str
    title: str
    collect: Callable[[Any], Any]
    render: Callable[[Any], Sequence[str]]

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.title.strip():
            raise ValueError("ExtraSection 的 key 與 title 必填")


@dataclass(frozen=True)
class RuleNode:
    """結構規則的條件看得到的節點。刻意不帶節點名：條件寫死名單的話，新增的節點不會被涵蓋，
    而且不會有任何訊息。"""

    flow: str | None
    kind: str
    tools: tuple[str, ...]
    effects: frozenset[str]   # 這些工具的副作用，`Effect` 的值，例：{"read", "write"}
    reads: tuple[str, ...]
    writes: tuple[str, ...]


@dataclass(frozen=True)
class StructureRule:
    """全稱規則：符合 `applies` 的每個項目節點都要是 `interface` 的實例，少一個就是沒接上。

    `condition` 是條件的說明，印在文件上。節點要以物件掛上圖（`add_node("x", Node())`）。
    一個節點都沒選到也算沒守住：空的「全部都有」不能當成綠。子圖裡每一層的節點都算。
    沒有 `@node_io`、或工具沒宣告副作用的節點，條件看不到它的資料，沒實作就算沒守住。
    """

    checkpoint: Checkpoint
    interface: type
    condition: str
    applies: Callable[[RuleNode], bool]

    def __post_init__(self) -> None:
        if not self.condition.strip():
            raise ValueError("StructureRule 的 condition 必填")
        # 沒標 @runtime_checkable 的 Protocol 在這裡就丟 TypeError
        if isinstance(_no_tools, self.interface):
            raise ValueError(f"{self.interface.__qualname__} 連普通函式都符合，規則永遠是綠的："
                             "介面要有 __call__ 以外的方法，或改用 NodeBase 的子類別")


def _no_tools() -> Sequence[Any]:
    return ()


@dataclass(frozen=True)
class GraphDocProject:
    slug: str
    config_path: Path
    build_agent: Callable[[], Any]
    tools: Callable[[], Sequence[Any]] = _no_tools
    llm_roles: Callable[[], Any] | None = None
    guardrail_policies: GuardrailPolicies | None = None
    invariant_checks: InvariantRegistry = field(default_factory=InvariantRegistry)
    sections: tuple[ExtraSection, ...] = ()
    structure_rules: tuple[StructureRule, ...] = ()

    def __post_init__(self) -> None:
        if not self.slug.strip() or "/" in self.slug:
            raise ValueError(f"slug 不可空白或含 /：{self.slug!r}")
        keys = [s.key for s in self.sections]
        dup = sorted({k for k in keys if keys.count(k) > 1})
        if dup:
            raise ValueError(f"擴充段落 key 重複：{dup}")


def import_ref(module: str, name: str) -> Any:
    """`module` 裡名為 `name` 的物件。找不到直接 raise，訊息指出是哪一筆登記。"""
    mod = importlib.import_module(module)
    if not hasattr(mod, name):
        raise LookupError(f"{module} 沒有 {name}——設定檔登記錯了，或常數改名了")
    return getattr(mod, name)  # 動態取值：名稱來自設定檔的登記


def load_project(ref: str) -> GraphDocProject:
    """`模組:名稱` → `GraphDocProject`。"""
    module, sep, name = ref.partition(":")
    if not sep or not module or not name:
        raise ValueError(f"--project 要寫成 模組:名稱，收到 {ref!r}")
    project = import_ref(module, name)
    if not isinstance(project, GraphDocProject):
        raise TypeError(f"{ref} 不是 GraphDocProject，是 {type(project).__name__}")
    return project


def load_config(path: Path) -> GeneratorConfig:
    with path.open("rb") as f:
        return GeneratorConfig.from_mapping(tomllib.load(f))


def load_invariants(path: Path) -> tuple[InvariantSpec, ...]:
    with path.open("rb") as f:
        return parse_invariants(tomllib.load(f))
