"""manifest 的型別：手寫的唯一來源。JSON Schema 由它產生（`dev.manifest.schema`）。

形狀與每個欄位的意思寫在本子套件的 README。這裡只放型別、跨欄位的規則與版本雜湊。

## 跨欄位的規則（JSON Schema 表達不了的那幾條，產生 schema 時另外附上能表達的部分）

- 節點 id 不重複；`metadata.group` 要是頂層 `groups` 裡的 id（分組名稱只放頂層）
- 邊的兩端要是節點 id，或該層的開始、結束（`__start__`、`__end__`、`<子圖>/__start__`）
- 條件邊（`conditional: true`）一定要有 `data.label`：菱形裡寫要判斷什麼

## 版本雜湊

`compute_version(manifest)` 對「內容」算 sha256，取前 16 個十六進位字元。內容是 manifest 去掉
`version` 與 `schemaVersion` 之後：

1. 值為 `None` 的選填欄位視同沒寫（不出現在序列化結果）
2. `nodes` 依 `id`、`edges` 依（`source`、`target`、`conditional`、`data.label`）、`groups`、
   `outcomes`、`effects` 依 `id`、`tools` 依 `name` 排序；節點的 `emits` 去重後排序。`examples` 的順序算內容，不排
3. `json.dumps(sort_keys=True, ensure_ascii=False, separators=(",", ":"))`，UTF-8 編碼後雜湊

所以同一份內容換個 dict 鍵順序、換個節點或邊的列出順序，算出同一個值；改任何一個標籤、
一條提示、一個結果種類，值就變。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: 格式版本。欄位加、刪、改意思都要升（schema 不收未知欄位，舊讀取端會拒收新欄位），同時改 README 與重新產生 JSON Schema。
#: 新產的 manifest 一律帶這個值；驗證收 `SUPPORTED_SCHEMA_VERSIONS` 裡的每一版，存檔裡的舊版照樣讀得回來
SCHEMA_VERSION: Literal[3] = 3
#: 讀得懂的格式版本。1 → 2：節點宣告加選填的 `open_exit`；2 → 3：領域層與技術層（`layer`、`tools`、`effects`）
SUPPORTED_SCHEMA_VERSIONS: tuple[int, ...] = (1, 2, 3)
#: 第一個有 `nodes[].metadata.open_exit` 的格式版本
OPEN_EXIT_SINCE = 2
#: 第一個有 `nodes[].metadata.layer`、頂層 `tools`、`effects` 的格式版本
LAYERS_SINCE = 3
#: `nodes[].metadata.layer` 唯一的值：這個節點只在技術層出現
TECHNICAL = "technical"

#: 每一層的開始與結束。邊可以接到它們，它們不列在 `nodes`
START = "__start__"
END = "__end__"
#: 子圖內節點 id 的分隔：`外層/內層`，與執行中事件的 `stepName`、紀錄裡的節點名相同
SEP = "/"

_STRICT = ConfigDict(extra="forbid", populate_by_name=True)
_TEXT = Field(min_length=1)


class Group(BaseModel):
    """一個分組。節點的 `metadata.group` 指到這裡的 `id`。"""

    model_config = _STRICT

    id: str = _TEXT
    label: str = _TEXT


class NodeMetadata(BaseModel):
    """節點給人看的宣告。"""

    model_config = _STRICT

    label: str = _TEXT
    domain: str | None = Field(default=None, min_length=1)
    group: str | None = Field(default=None, min_length=1)
    parallel_group: str | None = Field(default=None, min_length=1)
    emits: list[str] | None = Field(default=None, min_length=1)
    #: 這個節點是 Routing 的開放出口（分流認不出的問題由模型從唯讀工具自己挑著答）。
    #: 只寫 `true` 或不寫；紀錄與畫面靠它認出「這一輪走了出口」
    open_exit: Literal[True] | None = None
    #: 只寫 `"technical"` 或不寫（3 版起）：這個節點只在技術層出現（例 LangChain middleware 的節點）。
    #: 領域層不畫它；它真的起作用時，領域層改畫 `effects` 裡對應的那一句
    layer: Literal["technical"] | None = None


class Node(BaseModel):
    model_config = _STRICT

    id: str = _TEXT
    metadata: NodeMetadata


class EdgeData(BaseModel):
    model_config = _STRICT

    label: str = _TEXT


class Edge(BaseModel):
    """一條邊。條件邊的 `data.label` 是菱形裡的判斷文字。"""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        # 條件邊一定要標判斷：這條寫進 JSON Schema，前端產生的型別驗證同一件事
        json_schema_extra={
            "if": {"properties": {"conditional": {"const": True}}, "required": ["conditional"]},
            "then": {"required": ["data"]},
        },
    )

    source: str = _TEXT
    target: str = _TEXT
    conditional: bool
    data: EdgeData | None = None

    @model_validator(mode="after")
    def _conditional_needs_label(self) -> Edge:
        if self.conditional and self.data is None:
            raise ValueError(f"條件邊 {self.source} → {self.target} 沒有 data.label：菱形裡要寫判斷什麼")
        return self


class ToolLabel(BaseModel):
    """一個工具在領域層的名字（3 版起）。工具節點的一步依它組成「讀單子：<對象>」。"""

    model_config = _STRICT

    name: str = _TEXT
    label: str = _TEXT
    #: 選填：對象參數名。步驟事件與紀錄的 `toolCalls[].target` 是這個參數的值
    target: str | None = Field(default=None, min_length=1)


class EffectLabel(BaseModel):
    """一種 middleware 結果在領域層的那一句（3 版起），例 `limit_reached` → 「查到上限，用手上的資料回答」。"""

    model_config = _STRICT

    id: str = _TEXT
    label: str = _TEXT


class Outcome(BaseModel):
    """整次執行的一種結果。"""

    model_config = _STRICT

    id: str = _TEXT
    label: str = _TEXT


class Manifest(BaseModel):
    """一個 agent 的宣告。欄位意思見 README。"""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        title="AgentManifest",
        # 舊版沒有的欄位寫進 JSON Schema，只用 schema 驗證的讀取端也擋得到（Python 另由 cross_field_errors 擋）：
        # 1 版沒有 `open_exit`；1、2 版沒有 `layer`、`tools`、`effects`
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"schemaVersion": {"const": 1}}, "required": ["schemaVersion"]},
                    "then": {
                        "properties": {
                            "nodes": {"items": {"properties": {"metadata": {"not": {"required": ["open_exit"]}}}}}
                        }
                    },
                },
                {
                    "if": {"properties": {"schemaVersion": {"enum": [1, 2]}}, "required": ["schemaVersion"]},
                    "then": {
                        "not": {"anyOf": [{"required": ["tools"]}, {"required": ["effects"]}]},
                        "properties": {
                            "nodes": {"items": {"properties": {"metadata": {"not": {"required": ["layer"]}}}}}
                        },
                    },
                },
            ],
        },
    )

    schema_version: Literal[1, 2, 3] = Field(default=SCHEMA_VERSION, alias="schemaVersion")
    id: str = _TEXT
    name: str = _TEXT
    version: str = Field(pattern=r"^[0-9a-f]{16}$")
    groups: list[Group] = Field(default_factory=list)
    nodes: list[Node] = Field(min_length=1)
    edges: list[Edge] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    outcomes: list[Outcome] | None = None
    #: 3 版起，選填：工具在領域層的名字
    tools: list[ToolLabel] | None = None
    #: 3 版起，選填：middleware 起作用時領域層的那一句
    effects: list[EffectLabel] | None = None

    @model_validator(mode="after")
    def _cross_field(self) -> Manifest:
        errors = cross_field_errors(self)
        if errors:
            raise ValueError("；".join(errors))
        return self

    def to_json(self) -> dict[str, Any]:
        """線材格式：欄位用別名（`schemaVersion`），沒寫的選填欄位不出現。"""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def _endpoints(node_ids: set[str]) -> set[str]:
    """邊可以接的 id：節點本身，加上每一層的開始、結束。"""
    allowed = {START, END}
    for node_id in node_ids:
        allowed |= {f"{node_id}{SEP}{START}", f"{node_id}{SEP}{END}"}
    return node_ids | allowed


def cross_field_errors(manifest: Manifest) -> list[str]:
    """JSON Schema 表達不了的規則。"""
    errors: list[str] = []
    ids = [n.id for n in manifest.nodes]
    duplicated = sorted({i for i in ids if ids.count(i) > 1})
    if duplicated:
        errors.append(f"節點 id 重複：{duplicated}")
    group_ids = [g.id for g in manifest.groups]
    if len(set(group_ids)) != len(group_ids):
        errors.append(f"分組 id 重複：{sorted(group_ids)}")
    known_groups = set(group_ids)
    for node in manifest.nodes:
        group = node.metadata.group
        if group is not None and group not in known_groups:
            errors.append(f"節點 {node.id} 的 group {group!r} 不在頂層 groups 的 id 裡（分組名稱只放頂層）")
    if manifest.schema_version < OPEN_EXIT_SINCE:
        old = [n.id for n in manifest.nodes if n.metadata.open_exit]
        if old:
            errors.append(
                f"節點 {old} 寫了 open_exit，但 schemaVersion 是 {manifest.schema_version}："
                f"這個欄位從 {OPEN_EXIT_SINCE} 版才有"
            )
    if manifest.schema_version < LAYERS_SINCE:
        layered = [n.id for n in manifest.nodes if n.metadata.layer]
        extra = [k for k in ("tools", "effects") if getattr(manifest, k) is not None]
        if layered or extra:
            errors.append(
                f"schemaVersion 是 {manifest.schema_version}，卻寫了 {extra + ([f'nodes {layered} 的 layer'] if layered else [])}："
                f"這些欄位從 {LAYERS_SINCE} 版才有"
            )
    for key, items, field_name in (
        ("tools", manifest.tools, "name"),
        ("effects", manifest.effects, "id"),
    ):
        keys = [getattr(i, field_name) for i in items or ()]
        if len(set(keys)) != len(keys):
            errors.append(f"{key} 的 {field_name} 重複：{sorted(keys)}")
    allowed = _endpoints(set(ids))
    for edge in manifest.edges:
        for end in (edge.source, edge.target):
            if end not in allowed:
                errors.append(f"邊 {edge.source} → {edge.target} 接到不存在的節點 {end}")
    if manifest.outcomes is not None:
        outcome_ids = [o.id for o in manifest.outcomes]
        if len(set(outcome_ids)) != len(outcome_ids):
            errors.append(f"結果種類 id 重複：{sorted(outcome_ids)}")
    return errors


def canonical_content(data: dict[str, Any]) -> dict[str, Any]:
    """算版本用的內容：去掉 `version`、`schemaVersion` 與 `None`，無序的清單排序。見模組 docstring。"""
    content = _drop_none({k: v for k, v in data.items() if k not in ("version", "schemaVersion", "schema_version")})
    nodes = []
    for node in content.get("nodes") or []:
        node = dict(node)
        meta = dict(node.get("metadata") or {})
        if "emits" in meta:
            meta["emits"] = sorted(set(meta["emits"]))
        node["metadata"] = meta
        nodes.append(node)
    content["nodes"] = sorted(nodes, key=lambda n: str(n.get("id")))
    content["edges"] = sorted(
        content.get("edges") or [],
        key=lambda e: (
            str(e.get("source")),
            str(e.get("target")),
            bool(e.get("conditional")),
            str((e.get("data") or {}).get("label") or ""),
        ),
    )
    content["groups"] = sorted(content.get("groups") or [], key=lambda g: str(g.get("id")))
    if "outcomes" in content:
        content["outcomes"] = sorted(content["outcomes"], key=lambda o: str(o.get("id")))
    if "tools" in content:
        content["tools"] = sorted(content["tools"], key=lambda t: str(t.get("name")))
    if "effects" in content:
        content["effects"] = sorted(content["effects"], key=lambda e: str(e.get("id")))
    content.setdefault("examples", [])
    return content


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_drop_none(v) for v in value]
    return value


def compute_version(data: dict[str, Any]) -> str:
    """manifest 內容的雜湊（16 個十六進位字元）。`data` 是線材格式的 dict，`version` 有沒有都行。"""
    text = json.dumps(canonical_content(data), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def make_manifest(data: dict[str, Any]) -> Manifest:
    """自己組 manifest 的 agent 用：給線材格式的 dict（不必帶 `version`），算好版本並過驗證。

    帶了 `version` 而對不上內容時丟 `ValueError`：版本是內容的雜湊，不是自己取的名字。
    """
    computed = compute_version(data)
    given = data.get("version")
    if given is not None and given != computed:
        raise ValueError(f"version {given!r} 與內容的雜湊 {computed!r} 對不上")
    return Manifest.model_validate({**data, "version": computed})


def validate_manifest(data: dict[str, Any]) -> Manifest:
    """驗一份線材格式的 manifest：形狀、跨欄位規則、`version` 等於內容的雜湊。"""
    manifest = Manifest.model_validate(data)
    computed = compute_version(data)
    if manifest.version != computed:
        raise ValueError(f"version {manifest.version!r} 與內容的雜湊 {computed!r} 對不上")
    return manifest


__all__ = [
    "END",
    "LAYERS_SINCE",
    "OPEN_EXIT_SINCE",
    "SCHEMA_VERSION",
    "SEP",
    "SUPPORTED_SCHEMA_VERSIONS",
    "START",
    "TECHNICAL",
    "Edge",
    "EdgeData",
    "EffectLabel",
    "Group",
    "Manifest",
    "Node",
    "NodeMetadata",
    "Outcome",
    "ToolLabel",
    "canonical_content",
    "compute_version",
    "cross_field_errors",
    "make_manifest",
    "validate_manifest",
]
