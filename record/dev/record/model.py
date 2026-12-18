"""對話紀錄的資料型別：回答、訊號、評估案例、存取紀錄。

## 三層分開

| 層 | 存什麼 | 誰管 |
|---|---|---|
| 執行狀態 | LangGraph checkpoint | checkpointer，綁 graph 版本，可以清 |
| 對話紀錄與訊號 | 回答、訊號、評估案例 | 本套件，只增不改 |
| 追蹤 | span | 追蹤系統；回答只記 trace id |

checkpoint 是 LangGraph 的內部格式，graph 改版就可能讀不回來；評估要的是穩定的紀錄。
清掉執行狀態不能連帶清掉紀錄，所以紀錄另存。

## 行為者一律帶當下的角色

每筆異動都記「誰、什麼角色、什麼時候」。只記 id 的話，角色之後換了，紀錄就說不出
他當時有沒有權限。所以行為者是 `Actor(user_id, role)` 一起傳，兩個都不得空。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class SignalKind(StrEnum):
    """訊號種類。封閉列舉：項目不能自己加種類，系統訊號的子類才由項目宣告。"""

    THUMBS_DOWN = "thumbs_down"
    REGENERATE = "regenerate"
    SYSTEM = "system"


class SignalSource(StrEnum):
    USER = "user"
    SYSTEM = "system"


# 種類決定來源，不讓呼叫端另外指定，免得寫出「使用者送的系統訊號」
SOURCE_OF_KIND: dict[SignalKind, SignalSource] = {
    SignalKind.THUMBS_DOWN: SignalSource.USER,
    SignalKind.REGENERATE: SignalSource.USER,
    SignalKind.SYSTEM: SignalSource.SYSTEM,
}

# 進待確認佇列的種類。重新產生只是「使用者想換一個」，不一定代表答錯，不進佇列
REVIEW_KINDS: frozenset[SignalKind] = frozenset({SignalKind.THUMBS_DOWN, SignalKind.SYSTEM})


class CaseStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class TurnKind(StrEnum):
    """這一輪是怎麼開始的。"""

    MESSAGE = "message"
    TOOL_RESULTS = "tool_results"
    RESUME = "resume"
    AGENT_INITIATED = "agent_initiated"


NOTE_MAX_LEN = 500
SUBTYPE_PATTERN = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class Actor:
    """行為者與他行為當下的角色。"""

    user_id: str
    role: str

    def __post_init__(self) -> None:
        if not self.user_id or not self.role:
            raise ValueError(f"Actor 的 user_id 與 role 都不得空：{self!r}")


@dataclass(frozen=True)
class AgentVersion:
    """回答當下的 agent 版本：graph 與提示詞各一個字串，格式由項目決定（例：git sha、提示詞指紋）。"""

    graph: str
    prompt: str

    def __post_init__(self) -> None:
        if not self.graph or not self.prompt:
            raise ValueError(f"AgentVersion 的 graph 與 prompt 都不得空：{self!r}")


@dataclass(frozen=True)
class ConversationKey:
    """對話鍵 `<agent>:<租戶>:<使用者>:<thread 雜湊>`，與 checkpointer 的 thread_id 同一個格式。

    同一個前端 threadId 換了使用者，雜湊前的命名空間就不同，是另一段對話。
    """

    agent: str
    tenant_id: str
    user_id: str
    thread_hash: str

    @classmethod
    def parse(cls, key: str, *, tenant_id: str | None = None, user_id: str | None = None) -> ConversationKey:
        """拆對話鍵。

        agent 取第一個冒號前、雜湊取最後一個冒號後（兩者由伺服器產生，不含冒號）。租戶與
        使用者來自身分提供者，可能含冒號（例：`provider:id`），拆不出唯一答案；這時要給
        `tenant_id`、`user_id`，這裡只核對中段是不是剛好等於 `<租戶>:<使用者>`。
        """
        agent, sep, rest = key.partition(":")
        head, sep2, thread_hash = rest.rpartition(":")
        if not (agent and sep and sep2 and head and thread_hash):
            raise ValueError(f"對話鍵要是 <agent>:<租戶>:<使用者>:<thread 雜湊> 四段：{key!r}")
        if tenant_id is not None and user_id is not None:
            if not tenant_id or not user_id or head != f"{tenant_id}:{user_id}":
                raise ValueError(f"對話鍵的租戶與使用者對不上 {tenant_id!r}、{user_id!r}：{key!r}")
            return cls(agent, tenant_id, user_id, thread_hash)
        parts = head.split(":")
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"對話鍵拆不出唯一的租戶與使用者，要給 tenant_id、user_id：{key!r}")
        return cls(agent, parts[0], parts[1], thread_hash)

    @staticmethod
    def check_shape(key: str) -> None:
        """只核對形狀（agent、中段、雜湊都在），不拆租戶與使用者。"""
        agent, sep, rest = key.partition(":")
        head, sep2, thread_hash = rest.rpartition(":")
        if not (agent and sep and sep2 and head and thread_hash and ":" in head):
            raise ValueError(f"對話鍵要是 <agent>:<租戶>:<使用者>:<thread 雜湊> 四段：{key!r}")

    def __str__(self) -> str:
        return f"{self.agent}:{self.tenant_id}:{self.user_id}:{self.thread_hash}"


@dataclass(frozen=True)
class ToolCallTarget:
    """工具節點的一次工具呼叫：工具名，與標籤檔宣告的對象參數的值（沒宣告或沒給為 None）。"""

    name: str
    target: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, **({"target": self.target} if self.target is not None else {})}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ToolCallTarget:
        target = d.get("target")
        return cls(name=str(d["name"]), target=str(target) if target is not None else None)


@dataclass(frozen=True)
class NodeTiming:
    """一輪裡走過的一個節點。子圖內的節點名是 `外層/內層`；沒有模型呼叫的節點 token 為 0。

    `tool_calls`：工具節點這一步呼叫的工具（領域層組「讀單子：<單號>」用）。
    `effect`：LangChain middleware 節點這一步真的起作用時的結果種類（例 `limit_reached`）。
    兩者沒有就不寫進 dict，舊紀錄讀回來是空的。
    """

    node: str
    duration_ms: int
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: tuple[ToolCallTarget, ...] = ()
    effect: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "node": self.node,
            "duration_ms": self.duration_ms,
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
        if self.tool_calls:
            out["tool_calls"] = [c.to_dict() for c in self.tool_calls]
        if self.effect is not None:
            out["effect"] = self.effect
        return out

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> NodeTiming:
        effect = d.get("effect")
        return cls(
            node=str(d["node"]),
            duration_ms=int(d["duration_ms"]),
            model_calls=int(d.get("model_calls", 0)),
            input_tokens=int(d.get("input_tokens", 0)),
            output_tokens=int(d.get("output_tokens", 0)),
            tool_calls=tuple(ToolCallTarget.from_dict(c) for c in d.get("tool_calls") or ()),
            effect=str(effect) if effect is not None else None,
        )


@dataclass(frozen=True)
class TurnTiming:
    """一輪的耗時摘要：總耗時與走過的節點（依開始順序，同一節點走兩次就是兩項）。

    寫回答的當下在行程內收，不事後向追蹤服務查：span 是批次送出的，那一刻多半還沒到。
    """

    total_ms: int
    nodes: tuple[NodeTiming, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"total_ms": self.total_ms, "nodes": [n.to_dict() for n in self.nodes]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TurnTiming:
        return cls(total_ms=int(d["total_ms"]), nodes=tuple(NodeTiming.from_dict(n) for n in d.get("nodes") or ()))


class DecisionAction(StrEnum):
    """人對中斷卡片的回應。認不得的決定一律記成取消（與 `dev.chat.confirm_gate.read_decision` 同一個預設）。"""

    CONFIRM = "confirm"
    CANCEL = "cancel"


@dataclass(frozen=True)
class Decision:
    """續答那一輪人的決定：誰（已驗身分與當下角色）、何時、回應哪個中斷、哪個動作，修改後的內容與理由有才帶。

    `interrupt_id` 對得上中斷那一輪回答的 `interrupt_ids`（同一個對話鍵），兩筆查得出是同一件事。
    """

    user_id: str
    role: str
    decided_at: datetime
    interrupt_id: str | None
    action: DecisionAction
    edited: Any = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if not self.user_id or not self.role:
            raise ValueError(f"Decision 的 user_id 與 role 都不得空：{self!r}")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "user_id": self.user_id,
            "role": self.role,
            "decided_at": self.decided_at.isoformat(),
            "interrupt_id": self.interrupt_id,
            "action": self.action.value,
        }
        if self.edited is not None:
            out["edited"] = self.edited
        if self.reason is not None:
            out["reason"] = self.reason
        return out

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Decision:
        return cls(
            user_id=str(d["user_id"]),
            role=str(d["role"]),
            decided_at=datetime.fromisoformat(str(d["decided_at"])),
            interrupt_id=d.get("interrupt_id"),
            action=DecisionAction(d["action"]),
            edited=d.get("edited"),
            reason=d.get("reason"),
        )


@dataclass(frozen=True)
class NewAnswer:
    """要寫入的一輪回答。`agent` 從對話鍵取；租戶與使用者另外傳並核對對話鍵，兩邊對不上就拒收。"""

    conversation_key: str
    client_thread_id: str
    tenant_id: str
    actor: Actor
    version: AgentVersion
    trace_id: str | None
    turn_kind: TurnKind
    question: str
    answer: str
    tool_calls: tuple[dict[str, Any], ...]
    outcome: str
    # 從哪個入口來（值由項目定，例 `web`、`mcp`）；耗時摘要收不到時為 None
    entry: str | None = None
    timing: TurnTiming | None = None
    # 回答當下的 agent 宣告版本（`dev.manifest` 的 `version`，內容雜湊）；沒接 manifest 的為 None。
    # 欄名在資料表與管理端回應是 `version`；這裡的 `version` 已是 graph 與提示詞版本，所以另取名
    manifest_version: str | None = None
    # 這一輪停在哪幾張中斷卡片（LangGraph `Interrupt.id`）；沒中斷是空的
    interrupt_ids: tuple[str, ...] = ()
    # 續答那一輪人的決定；不是續答是 None
    decision: Decision | None = None
    # agent 交的依據清單，每項 `{source, label, url?, excerpt?, version?, readAt?}`；agent 沒交是 None（與交了空清單不同）
    evidence: tuple[dict[str, Any], ...] | None = None
    # 這一輪的追問 `{asked, candidates}`；沒有追問是 None
    clarify: dict[str, Any] | None = None
    # agent 自訂的明細，一個 JSON object；格式由 agent 定，這裡照存不解讀。沒交是 None
    detail: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        try:
            ConversationKey.parse(self.conversation_key, tenant_id=self.tenant_id, user_id=self.actor.user_id)
        except ValueError as e:
            raise ValueError(f"回答只能記在提問者自己的對話上：{e}") from e

    @property
    def key(self) -> ConversationKey:
        return ConversationKey.parse(self.conversation_key, tenant_id=self.tenant_id, user_id=self.actor.user_id)


@dataclass(frozen=True)
class Answer:
    answer_id: str
    conversation_key: str
    client_thread_id: str
    agent: str
    tenant_id: str
    user_id: str
    actor_role: str
    graph_version: str
    prompt_version: str
    trace_id: str | None
    turn_kind: TurnKind
    question: str
    answer: str
    tool_calls: tuple[dict[str, Any], ...]
    outcome: str
    created_at: datetime
    entry: str | None = None
    timing: TurnTiming | None = None
    manifest_version: str | None = None
    interrupt_ids: tuple[str, ...] = ()
    decision: Decision | None = None
    evidence: tuple[dict[str, Any], ...] | None = None
    clarify: dict[str, Any] | None = None
    detail: dict[str, Any] | None = None


@dataclass(frozen=True)
class AnswerPage:
    """依 agent 列出回答的一頁，新的在前。`next_cursor` 是不透明字串，`None` 代表沒有下一頁。"""

    answers: tuple[Answer, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class Signal:
    signal_id: str
    answer_id: str
    kind: SignalKind
    subtype: str | None
    source: SignalSource
    actor_id: str
    actor_role: str
    note: str | None
    created_at: datetime


@dataclass(frozen=True)
class CaseRevision:
    """評估案例的一個版本。改狀態不改舊列，另寫一筆並以 `supersedes` 指向被取代的那筆。"""

    revision_id: str
    case_id: str
    answer_id: str
    status: CaseStatus
    expected_output: dict[str, Any]
    reference_answer: str | None
    actor_id: str
    actor_role: str
    supersedes: str | None
    created_at: datetime


@dataclass(frozen=True)
class ConversationSummary:
    """某使用者的一段對話，給「過去的對話」列表。"""

    conversation_key: str
    client_thread_id: str
    agent: str
    first_question: str
    answer_count: int
    started_at: datetime
    last_at: datetime


@dataclass(frozen=True)
class ReviewItem:
    """待確認佇列的一筆：有倒讚或系統訊號、還沒轉成評估案例的回答。"""

    answer: Answer
    signals: tuple[Signal, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class AccessRecord:
    """有人查看了別人的對話。誰看得到由項目決定，組件只負責留下紀錄。"""

    access_id: str
    viewer_id: str
    viewer_role: str
    conversation_key: str
    reason: str | None
    created_at: datetime
    # 查看的是哪一筆回答；依對話記的那種為 None
    answer_id: str | None = None


def check_signal(kind: SignalKind, subtype: str | None, note: str | None) -> None:
    """訊號的欄位規則，寫入前檢查。"""
    if kind is SignalKind.SYSTEM:
        if not subtype or not SUBTYPE_PATTERN.fullmatch(subtype):
            raise ValueError(f"系統訊號要有子類，只收 [a-z][a-z0-9_]*：{subtype!r}")
    elif subtype is not None:
        raise ValueError(f"只有系統訊號有子類，{kind.value} 不收：{subtype!r}")
    if note is not None and len(note) > NOTE_MAX_LEN:
        raise ValueError(f"備註最多 {NOTE_MAX_LEN} 字，收到 {len(note)} 字")
