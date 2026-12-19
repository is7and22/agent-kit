"""文件產生器的設定檔 schema：項目登記哪些 prompt、slot、需求文件、非節點檢查點。

prompt 有兩種登記法，可以混用：`[[prompts]]` 指到模組裡的字串常數；`[[prompt_files]]`
指到提示詞檔（`dev-prompts` 的 `.prompt`），配 `prompt_lock` 時文件多印評估狀態。

`node_labels` 選填，指到節點標籤檔：流程圖的節點顯示宣告的名稱，沒有就顯示節點 id。

設定檔是人寫的宣告。這裡只定形狀與驗證，不讀檔：讀檔（TOML）是產生器的事。驗證
在載入當下做，登記錯（模組名、檢查點 id 打錯、理由空白）直接 raise，不讓它變成
文件上一格看似正常的空白。

## 三種非節點檢查點

有些檢查點不掛在任何節點上（例如評估在部署閘門裡）。「不在節點上」不等於「沒有」，
所以分三種宣告，各有必填欄位：

| 鍵 | 必填 | 意思 |
|---|---|---|
| `non_node_checkpoints` | `where` | 有做，實作在節點以外的這個位置 |
| `not_applicable_checkpoints` | `reason` | 刻意不做 |
| `partial_checkpoints` | `pending` | 只做了一半，缺的是這一半 |

沒有理由的「不適用」跟「忘了宣告」在文件上長得一樣，而兩者該採取的行動相反。

`unverifiable_checkpoints` 是另一件事：黑箱測試、程式檢查、評估都驗不到的檢查點，要寫理由類別
（`UNVERIFIABLE_CATEGORIES`）與理由。可以跟上面三種並存：那三種說有沒有做，這一種說能不能印證。

`extra_inputs` 選填：產生器從圖與 import 推不出、但會影響 agent 行為的檔或目錄（相對於設定檔），算進輸入指紋。

## 由粗到細的流程說明

`context`（一句話、輸入、輸出、外部服務）、`pattern`（代理模式）、`stage_notes`（每階段一句話）、
`node_kinds`（推不出來的節點種類）、`failure_nodes`（失敗節點）全部選填，沒寫時產生器退回能從圖上
推出來的部分。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from dev.contracts.checkpoint import CHECKPOINT_IDS
from dev.contracts.standard_ref import StandardRef


@dataclass(frozen=True)
class PromptRef:
    """一個 system prompt 常數：`module` 裡名為 `name` 的字串。文件只印指紋。"""

    module: str
    name: str


@dataclass(frozen=True)
class PromptFileRef:
    """一支提示詞檔（`<名稱>.prompt`），`path` 相對於設定檔所在目錄。文件只印指紋。"""

    path: str

    @property
    def name(self) -> str:
        """檔名去掉 `.prompt`，跟 `dev.prompts.load_prompt` 的名稱同一個。"""
        filename = self.path.replace("\\", "/").rsplit("/", 1)[-1]
        return filename.removesuffix(".prompt")


@dataclass(frozen=True)
class SlotRef:
    """一組 slot 宣告：`flow` 用的是 `module` 裡名為 `name` 的 `SlotSpec` tuple。"""

    flow: str
    module: str
    name: str


@dataclass(frozen=True)
class NonNodeCheckpoint:
    """`standard`：選填，這個檢查點的做法依據的外部標準。"""

    checkpoint: str
    where: str
    standard: StandardRef | None = None


@dataclass(frozen=True)
class NotApplicableCheckpoint:
    checkpoint: str
    reason: str


@dataclass(frozen=True)
class PartialCheckpoint:
    checkpoint: str
    pending: str


#: 無法印證的理由類別：用途限制、物理刪除、其他
UNVERIFIABLE_CATEGORIES = ("usage_restriction", "physical_deletion", "other")


@dataclass(frozen=True)
class UnverifiableCheckpoint:
    checkpoint: str
    category: str
    reason: str


#: 代理模式的值域：Anthropic〈Building effective agents〉的分類
AGENT_PATTERNS = (
    "prompt-chaining", "routing", "parallelization",
    "orchestrator-workers", "evaluator-optimizer", "autonomous-agent",
)

#: 可以宣告的節點種類：模型、規則、工具、混合
NODE_KINDS = ("model", "rule", "tool", "mixed")


@dataclass(frozen=True)
class ContextItem:
    """脈絡圖上的一項輸入或輸出。"""

    name: str
    note: str


@dataclass(frozen=True)
class ExternalService:
    """脈絡圖上的一個外部服務。`covers` 是它對應到程式裡的哪些名稱（工具名、能力 id、
    `ExternalDataFlow.provider`），用來跟推出來的比對；沒寫就拿 `name` 比。"""

    name: str
    note: str
    covers: tuple[str, ...] = ()

    @property
    def covered(self) -> tuple[str, ...]:
        return self.covers or (self.name,)


@dataclass(frozen=True)
class AgentContext:
    """把 agent 當黑箱：一句話、輸入、輸出、外部服務。"""

    summary: str | None = None
    inputs: tuple[ContextItem, ...] = ()
    outputs: tuple[ContextItem, ...] = ()
    externals: tuple[ExternalService, ...] = ()


_CONTEXT_KEYS = frozenset({"summary", "inputs", "outputs", "externals"})

_TOP_KEYS = frozenset({
    "title", "prompts", "prompt_files", "prompt_lock", "slots",
    "requirement_doc", "requirement_pattern", "invariants",
    "non_node_checkpoints", "not_applicable_checkpoints", "partial_checkpoints",
    "unverifiable_checkpoints", "node_labels",
    "context", "pattern", "stage_notes", "node_kinds", "failure_nodes",
    "extra_inputs",
})


@dataclass(frozen=True)
class GeneratorConfig:
    """一個 agent 的產生器設定。"""

    title: str
    prompts: tuple[PromptRef, ...] = ()
    slots: tuple[SlotRef, ...] = ()
    requirement_doc: str | None = None
    requirement_pattern: str = r"R-\d{3}"
    invariants: str | None = None
    non_node_checkpoints: tuple[NonNodeCheckpoint, ...] = ()
    not_applicable_checkpoints: tuple[NotApplicableCheckpoint, ...] = ()
    partial_checkpoints: tuple[PartialCheckpoint, ...] = ()
    # 新欄位接在最後：照位置傳參數的既有呼叫不受影響
    prompt_files: tuple[PromptFileRef, ...] = ()
    prompt_lock: str | None = None
    #: 節點標籤檔（相對於設定檔），流程圖的節點名稱。格式見 `dev.graphdoc.labels`
    node_labels: str | None = None
    context: AgentContext = field(default_factory=AgentContext)
    #: 代理模式，`AGENT_PATTERNS` 之一；沒宣告就不顯示
    pattern: str | None = None
    #: 階段 id（標籤檔的 group，或預設階段的 id）→ 一句說明
    stage_notes: Mapping[str, str] = field(default_factory=dict)
    #: 節點 id → `NODE_KINDS` 之一。只補推不出來的；跟推出來的衝突時列出來
    node_kinds: Mapping[str, str] = field(default_factory=dict)
    #: 失敗節點的 id；沒宣告時產生器依節點名推
    failure_nodes: tuple[str, ...] = ()
    #: 測試與評估都驗不到的檢查點
    unverifiable_checkpoints: tuple[UnverifiableCheckpoint, ...] = ()
    #: 另外算進輸入指紋的檔或目錄（相對於設定檔）
    extra_inputs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("設定的 title 不可為空白")
        if self.pattern is not None and self.pattern not in AGENT_PATTERNS:
            raise ValueError(f"pattern 的 {self.pattern!r} 不是合法值：{list(AGENT_PATTERNS)}")
        for node_id, kind in self.node_kinds.items():
            if kind not in NODE_KINDS:
                raise ValueError(f"node_kinds 的 {node_id!r} 寫了 {kind!r}；合法值：{list(NODE_KINDS)}")
        seen: dict[str, str] = {}
        groups: tuple[tuple[str, Sequence[object]], ...] = (
            ("non_node_checkpoints", self.non_node_checkpoints),
            ("not_applicable_checkpoints", self.not_applicable_checkpoints),
            ("partial_checkpoints", self.partial_checkpoints),
        )
        for key, items in groups:
            for item in items:
                cp = getattr(item, "checkpoint")  # 動態取值：三種宣告共用 checkpoint 欄位
                if cp not in CHECKPOINT_IDS:
                    raise ValueError(f"{key} 的 {cp!r} 不是檢查點 id；合法值：{list(CHECKPOINT_IDS)}")
                if cp in seen:
                    raise ValueError(f"檢查點 {cp!r} 同時出現在 {seen[cp]} 與 {key}")
                seen[cp] = key
        listed: set[str] = set()
        for row in self.unverifiable_checkpoints:
            if row.checkpoint not in CHECKPOINT_IDS:
                raise ValueError(f"unverifiable_checkpoints 的 {row.checkpoint!r} 不是檢查點 id；合法值：{list(CHECKPOINT_IDS)}")
            if row.category not in UNVERIFIABLE_CATEGORIES:
                raise ValueError(f"unverifiable_checkpoints 的 category {row.category!r} 不是合法值："
                                 f"{list(UNVERIFIABLE_CATEGORIES)}")
            if row.checkpoint in listed:
                raise ValueError(f"unverifiable_checkpoints 重複登記 {row.checkpoint!r}")
            listed.add(row.checkpoint)
        flows = [s.flow for s in self.slots]
        dup = sorted({f for f in flows if flows.count(f) > 1})
        if dup:
            raise ValueError(f"slots 的 flow 重複登記：{dup}")
        names = [p.name for p in self.prompts] + [f.name for f in self.prompt_files]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise ValueError(f"prompts 與 prompt_files 的名稱重複登記：{dup}")
        for ref in self.prompt_files:
            if not ref.path.endswith(".prompt"):
                raise ValueError(f"prompt_files 的 {ref.path!r} 不是 .prompt 檔")

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> GeneratorConfig:
        """由解析後的設定檔內容建立。未知的鍵、缺必填欄位一律 raise。"""
        unknown = sorted(set(data) - _TOP_KEYS)
        if unknown:
            raise ValueError(f"設定檔有不認得的鍵 {unknown}；合法鍵：{sorted(_TOP_KEYS)}")
        return cls(
            title=_text(data, "title", "設定"),
            prompts=tuple(PromptRef(_text(d, "module", "prompts"), _text(d, "name", "prompts"))
                          for d in _rows(data, "prompts")),
            prompt_files=tuple(PromptFileRef(_text(d, "path", "prompt_files"))
                               for d in _rows(data, "prompt_files")),
            prompt_lock=_optional(data, "prompt_lock"),
            node_labels=_optional(data, "node_labels"),
            slots=tuple(SlotRef(_text(d, "flow", "slots"), _text(d, "module", "slots"),
                                _text(d, "name", "slots")) for d in _rows(data, "slots")),
            requirement_doc=_optional(data, "requirement_doc"),
            requirement_pattern=_optional(data, "requirement_pattern") or r"R-\d{3}",
            invariants=_optional(data, "invariants"),
            non_node_checkpoints=tuple(
                NonNodeCheckpoint(_text(d, "checkpoint", "non_node_checkpoints"),
                                  _text(d, "where", "non_node_checkpoints"),
                                  StandardRef(s) if (s := _optional(d, "standard")) else None)
                for d in _rows(data, "non_node_checkpoints")),
            not_applicable_checkpoints=tuple(
                NotApplicableCheckpoint(_text(d, "checkpoint", "not_applicable_checkpoints"),
                                        _text(d, "reason", "not_applicable_checkpoints"))
                for d in _rows(data, "not_applicable_checkpoints")),
            partial_checkpoints=tuple(
                PartialCheckpoint(_text(d, "checkpoint", "partial_checkpoints"),
                                  _text(d, "pending", "partial_checkpoints"))
                for d in _rows(data, "partial_checkpoints")),
            unverifiable_checkpoints=tuple(
                UnverifiableCheckpoint(*(_text(d, k, "unverifiable_checkpoints")
                                         for k in ("checkpoint", "category", "reason")))
                for d in _rows(data, "unverifiable_checkpoints")),
            context=_context(data),
            pattern=_optional(data, "pattern"),
            stage_notes=_text_table(data, "stage_notes"),
            node_kinds=_text_table(data, "node_kinds"),
            failure_nodes=_texts(data, "failure_nodes", "設定檔"),
            extra_inputs=_texts(data, "extra_inputs", "設定檔"),
        )


def _context(data: Mapping[str, object]) -> AgentContext:
    raw = data.get("context", {})
    if not isinstance(raw, Mapping):
        raise ValueError("設定檔的 context 必須是表格 [context]")
    unknown = sorted(set(raw) - _CONTEXT_KEYS)
    if unknown:
        raise ValueError(f"context 有不認得的鍵 {unknown}；合法鍵：{sorted(_CONTEXT_KEYS)}")

    def items(key: str) -> tuple[ContextItem, ...]:
        where = f"context.{key}"
        return tuple(ContextItem(_text(d, "name", where), _text(d, "note", where)) for d in _rows(raw, key))

    return AgentContext(
        summary=_optional(raw, "summary"),
        inputs=items("inputs"),
        outputs=items("outputs"),
        externals=tuple(
            ExternalService(_text(d, "name", "context.externals"), _text(d, "note", "context.externals"),
                            _texts(d, "covers", "context.externals"))
            for d in _rows(raw, "externals")),
    )


def _text_table(data: Mapping[str, object], key: str) -> dict[str, str]:
    raw = data.get(key, {})
    if not isinstance(raw, Mapping):
        raise ValueError(f"設定檔的 {key} 必須是表格 [{key}]")
    return {name: _text(raw, name, key) for name in raw}


def _texts(data: Mapping[str, object], key: str, where: str) -> tuple[str, ...]:
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(v, str) and v.strip() for v in raw):
        raise ValueError(f"{where} 的 {key} 必須是非空字串的清單")
    return tuple(v.strip() for v in raw)


def _rows(data: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(r, Mapping) for r in raw):
        raise ValueError(f"設定檔的 {key} 必須是表格陣列")
    return raw


def _text(data: Mapping[str, object], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 缺 {key}，或 {key} 是空白——空的宣告與沒有宣告在文件上長得一樣")
    return value.strip()


def _optional(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"設定檔的 {key} 必須是非空字串")
    return value.strip()
