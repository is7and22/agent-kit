"""AG-UI 接入端：把 `IntentRouter` 的事件流翻成 AG-UI 事件，掛成 FastAPI 路由。

這一層只做**協議轉換**。graph、護欄、checkpointer、節點宣告都不在這裡；同一個
agent 實例可以同時掛在別的接入端上。

## 事件型別

事件用官方 `ag-ui-protocol` 套件的 Pydantic 型別（`ag_ui.core`），序列化時
`by_alias=True` 得到前端認得的 camelCase 欄位，值為 `None` 的選用欄位由套件自己
省略。轉換邏輯（`to_agui_events`）仍是本模組自己寫的：來源事件的語意只有這裡知道。

## interrupt 與 resume

`IntentRouter` 撞到 interrupt 時就結束這一輪，resume 是**另一個 HTTP 請求**
（狀態在 checkpointer，不在連線裡）。AG-UI 的「run 在中斷處以
`RUN_FINISHED{outcome: interrupt}` 結束，客戶端開新 run 帶 `resume`」是同一件事。

續跑的三道防護（interruptId 比對、同一段對話一次一個 resume、錯誤文字不外洩）在
`build_copilot_router` 這一層，見 `_guarded_resume` 與 `_error_text`。`to_agui_events`
本身維持純轉換。

## 注入的東西

本模組不自己取任何外部資源，也不依賴任何追蹤套件：

| 參數 | 注入什麼 |
|---|---|
| `get_agent` | 從 request 取 agent（通常是 `lambda r: r.app.state.agent`） |
| `verify_token` | 驗 token，回已驗身分 `{tenant_id, user_id, user_token}`；驗不過自己丟 `HTTPException` |
| `get_checkpointer` | 給了才掛唯讀的 `/history` |
| `callbacks` | LangChain callbacks，原樣放進每一輪 graph 的 config |
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from weakref import WeakValueDictionary

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    Interrupt,
    RunErrorEvent,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from sse_starlette.sse import EventSourceResponse

from .attachments import Attachment, split_user_content
from .history import ThreadHistoryReader

if TYPE_CHECKING:
    from langchain_core.callbacks import BaseCallbackHandler
    from langgraph.checkpoint.base import BaseCheckpointSaver

    from dev.chat.core import DetailOf, RecordingConfig, TurnInput
    from dev.manifest import Manifest

# `Interrupt.reason` 是分類路由提示（`tool_call` / `input_required`），不是卡片型別。
# 本層的中斷都是「人在卡片上選或確認」，一律 input_required；卡片型別走 metadata。
REASON_INPUT_REQUIRED = "input_required"


# 對外的 RUN_ERROR 一律用固定文字；例外原文只進 log。呼叫端用 `error_message` 換。
RUN_ERROR_MESSAGE = "處理時發生錯誤，請稍後再試。"
# 帶 resume 的請求對不上正在等的卡片時送這句（已處理過、舊卡片、或根本沒有在等）。
RESUME_REJECTED_MESSAGE = "這個確認已經處理過或已失效，請重新整理後再試。"


class ResumeRejected(Exception):
    """resume 帶的 interruptId 對不上這段對話正在等的卡片。

    `error_message` 收得到它，要換拒絕的文字就判斷這個型別。
    """


class _ResumeLocks:
    """同一段對話（命名空間化後的 thread_id）的 resume 一次一個。

    帶同一個 interruptId 的兩個 resume（連點、兩個分頁）同時到時，兩個都在對方寫回
    checkpoint 前通過比對，寫入就跑兩次。鎖從比對包到串流結束，後到的等前一個跑完
    再比對，卡片那時已經不在等了，就被拒。

    `WeakValueDictionary`：沒有請求拿著的鎖自動消失，不隨對話數長大。
    **行程內的鎖**：多 worker 或多副本時擋不住跨行程的並行 resume。
    """

    def __init__(self) -> None:
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def for_key(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock


# 模組層級一份：同一個 agent 掛在兩個 router 上（例如兩個 prefix）時也要共用同一把鎖。
_RESUME_LOCKS = _ResumeLocks()


class ChatAgent(Protocol):
    """`build_copilot_router` 對 agent 的要求。`IntentRouter` 滿足它。

    續跑另外要 `async pending_interrupts(thread_id) -> list[str]`。不列在這裡，是為了
    不讓只跑一般對話的 agent 也得實作；但**少了它，所有 resume 都會被拒**。
    """

    def astream_events(self, message: str | None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]: ...

    def aresume_events(self, decision: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]: ...


async def to_agui_events(
    source: AsyncIterator[dict[str, Any]],
    *,
    thread_id: str,
    run_id: str,
    error_message: Callable[[BaseException], str] | None = None,
) -> AsyncIterator[BaseEvent]:
    """把 `IntentRouter` 的事件翻成 AG-UI 事件。純函式，沒有 IO。

    來源形狀：`{"event": "text"|"tool"|"ui"|"interrupt"|"done"|"error"|"client_tool_call",
    "data": "<json 字串>"}`。

    1. **`text` 要補出 START/END**。來源只有一塊一塊的文字、沒有訊息邊界；AG-UI 要
       START → CONTENT* → END。第一塊文字到才補 START：無條件先發的話，只有工具
       事件的回合會在前端留下一則空訊息。
    2. **`interrupt` 是終結事件**。來源 yield interrupt 後就結束、不再發 `done`，
       所以直接翻成 `RUN_FINISHED{outcome: interrupt}`。
    3. **`tool` / `ui` 原樣包進 CUSTOM**。它們是進度與畫面指令，不是工具呼叫，
       塞進 `TOOL_CALL_*` 會讓客戶端以為要執行東西。
    4. **`client_tool_call` 用 `TOOL_CALL_*`**。它就是一次工具呼叫：請客戶端執行並
       回傳結果，客戶端據此加一則 tool 訊息、開下一個 run。

    `error_message(exc)` 決定 `RUN_ERROR.message`。不給就是原文（例外的 `str`、來源
    `error` 事件的 message），只適合不對外的用途；對外的端點由 `build_copilot_router`
    一律給。來源的 `error` 事件只有字串（`IntentRouter` 自己接住例外），這裡包成
    `RuntimeError` 再交出去，原本的例外型別拿不到。
    """
    translator = AguiTranslator(thread_id=thread_id, run_id=run_id, error_message=error_message)
    yield translator.started()
    try:
        async for item in source:
            for event in translator.feed(item):
                yield event
    except Exception as e:  # noqa: BLE001 — 最外層：串流中途失敗也要給客戶端一個終結事件
        for event in translator.fail(e):
            yield event
        return
    # 來源提早結束（既沒 done 也沒 interrupt）也要收尾，否則客戶端會等到逾時
    for event in translator.close():
        yield event


class AguiTranslator:
    """`to_agui_events` 的轉換規則，一次吃一個來源事件。執行核心（`dev.chat.core`）也用它。

    `feed` 回這個來源事件翻出來的 AG-UI 事件（可能零個或多個）；`fail` 是串流中途丟例外；
    `close` 是來源結束。終結事件（`RUN_FINISHED`、`RUN_ERROR`）之後 `finished` 為真。
    """

    def __init__(
        self,
        *,
        thread_id: str,
        run_id: str,
        error_message: Callable[[BaseException], str] | None = None,
    ) -> None:
        self.thread_id = thread_id
        self.run_id = run_id
        self.error_message = error_message
        self.message_id = f"msg-{uuid.uuid4().hex[:12]}"
        self._emitted_tool_calls: set[str] = set()
        self._text_open = False
        self.finished = False

    def started(self) -> RunStartedEvent:
        return RunStartedEvent(thread_id=self.thread_id, run_id=self.run_id)

    def _end_text(self) -> list[BaseEvent]:
        if not self._text_open:
            return []
        self._text_open = False
        return [TextMessageEndEvent(message_id=self.message_id)]

    def feed(self, item: Mapping[str, Any]) -> list[BaseEvent]:
        name = item.get("event")
        raw = item.get("data") or "{}"
        out: list[BaseEvent] = []

        if name == "text":
            if not self._text_open:
                out.append(TextMessageStartEvent(message_id=self.message_id, role="assistant"))
                self._text_open = True
            chunk = _as_dict(_loads(raw)).get("chunk", "")
            if chunk:
                out.append(TextMessageContentEvent(message_id=self.message_id, delta=str(chunk)))

        elif name in ("interrupt", "done", "error"):
            out += self._end_text()
            if name == "interrupt":
                out.append(
                    RunFinishedEvent(
                        thread_id=self.thread_id,
                        run_id=self.run_id,
                        outcome=RunFinishedInterruptOutcome(
                            interrupts=[_interrupt_from_payload(_loads(raw))],
                        ),
                    )
                )
            elif name == "done":
                out.append(
                    RunFinishedEvent(
                        thread_id=self.thread_id,
                        run_id=self.run_id,
                        outcome=RunFinishedSuccessOutcome(),
                    )
                )
            else:
                message = str(_as_dict(_loads(raw)).get("message", "unknown error"))
                if self.error_message is not None:
                    message = self.error_message(RuntimeError(message))
                out.append(RunErrorEvent(message=message))
            self.finished = True

        elif name == "client_tool_call":
            call = _as_dict(_loads(raw))
            call_id = str(call.get("id") or f"call-{uuid.uuid4().hex[:12]}")
            # 去重在上游已經做了；這裡是第二道，只讓「協定被違反」在日誌留下痕跡。
            # 同一個 id 送兩次時客戶端會什麼都不執行，而伺服器照樣正常結束，
            # 兩邊都不會報錯。
            if call_id in self._emitted_tool_calls:
                logger.warning(
                    "[AGUI] 同一個 toolCallId 重複送出，已略過 | thread={} | toolCallId={} | name={}",
                    self.thread_id,
                    call_id,
                    call.get("name"),
                )
                return out
            self._emitted_tool_calls.add(call_id)
            # 掛在這一輪的訊息上，客戶端才知道是哪一則 assistant 要求的
            out.append(
                ToolCallStartEvent(
                    tool_call_id=call_id,
                    tool_call_name=str(call.get("name") or ""),
                    parent_message_id=self.message_id,
                )
            )
            # 參數一次送完：LLM 的 tool_calls 在節點結束時已經完整
            out.append(
                ToolCallArgsEvent(
                    tool_call_id=call_id,
                    delta=json.dumps(call.get("args") or {}, ensure_ascii=False),
                )
            )
            out.append(ToolCallEndEvent(tool_call_id=call_id))

        else:
            # tool / ui / 之後新增的事件：原樣保留，不猜語意
            out.append(CustomEvent(name=str(name), value=_loads(raw)))
        return out

    def fail(self, e: BaseException) -> list[BaseEvent]:
        if isinstance(e, ResumeRejected):
            pass  # 預期內的拒絕，`_guarded_resume` 已經記過 warning；不印 traceback
        else:
            logger.opt(exception=e).error("[AGUI] stream failed | thread={}", self.thread_id)
        out = self._end_text()
        out.append(RunErrorEvent(message=self.error_message(e) if self.error_message is not None else str(e)))
        self.finished = True
        return out

    def close(self) -> list[BaseEvent]:
        if self.finished:
            return []
        out = self._end_text()
        out.append(RunFinishedEvent(thread_id=self.thread_id, run_id=self.run_id, outcome=RunFinishedSuccessOutcome()))
        self.finished = True
        return out


def encode_sse(event: BaseEvent) -> dict[str, str]:
    """AG-UI 事件 → `sse_starlette` 吃的 `{"data": ...}`。

    `by_alias=True` 是線材格式的一部分：前端認的是 `threadId`、`messageId` 這類
    camelCase 欄位。少了它不會報錯，前端只是收不到值。
    """
    return {"data": event.model_dump_json(by_alias=True)}


async def _encoded(
    events: AsyncIterator[BaseEvent],
    error_message: Callable[[BaseException], str] | None = None,
) -> AsyncIterator[dict[str, str]]:
    """序列化放在這裡，失敗時補一個 RUN_ERROR，前端才知道這輪結束了。

    agent 送進來的 dict 若含不可序列化的值，事件建得出來、到這裡才會失敗。
    `error_message` 同 `to_agui_events`。
    """
    async for event in events:
        try:
            yield encode_sse(event)
        except (TypeError, ValueError) as e:  # pydantic 序列化失敗丟 PydanticSerializationError（ValueError 子類）
            logger.exception("[AG-UI] 事件序列化失敗 | type={}", event.type)
            text = error_message(e) if error_message is not None else f"事件序列化失敗：{type(e).__name__}"
            yield encode_sse(RunErrorEvent(message=text))
            return


def _interrupt_from_payload(payload: object) -> Interrupt:
    """interrupt payload → AG-UI 的 `Interrupt`。

    payload 的外殼由發出它的節點決定（慣例是 `{"type": ..., "payload": {...}}`）。
    **整包放進 `metadata`，不拆開分配到 AG-UI 的各欄位**：`reason` 是路由提示不是
    卡片型別，把 `type` 塞進去會讓它同時承擔兩種語意；前端靠 `metadata.type` 選卡片。
    """
    return Interrupt(
        id=f"int-{uuid.uuid4().hex[:12]}",
        reason=REASON_INPUT_REQUIRED,
        metadata=payload if isinstance(payload, dict) else {"payload": payload},
    )


def _loads(raw: object) -> Any:  # 來源 data 是任意 JSON
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, (str, bytes, bytearray)):
        return {"raw": raw}
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def extract_resume(body: dict[str, Any]) -> object:
    """從 `RunAgentInput` 取出要餵給 `Command(resume=...)` 的值，沒有就回 `None`。

    線材形狀（`@ag-ui/client` 的 `buildResumeArray`）：

        resume: [{interruptId, status: "resolved"|"cancelled", payload?, metadata?}]

    是**陣列**，`payload` 只在 `resolved` 時存在。原樣回傳整個陣列的話，節點拿到的是
    `[{...}]`，讀不到自己要的鍵，於是走進防呆分支；症狀像是查詢失敗，很難認。

    - 只取 `payload`：`{interruptId, status}` 是協議層欄位，節點不認識。
    - `cancelled` 送 `{"cancelled": True}`，不在這一層翻成各節點的取消語意；
      節點要顯式處理取消就讀這個鍵。
    - 只收頂層 `resume`。v0.1 另外收 `forwardedProps.command.resume`，v0.2 拿掉：
      `forwardedProps` 是客戶端任意轉交的欄位，留著它就多一條繞過 interruptId 比對的路。
    - 非陣列的單值原樣放行，不猜形狀。
    """
    entries = body.get("resume")
    if entries is None:
        return None

    if not isinstance(entries, list):
        return entries
    if not entries:
        return None

    if len(entries) > 1:
        # graph 一次只會暫停在一個節點上；收到第二筆代表設計外的情況。
        # 在這裡失敗，比隨便挑一筆讓節點拿到錯的值好查。
        raise HTTPException(
            status_code=422,
            detail=f"resume 帶了 {len(entries)} 筆，本層一次只支援一個 interrupt",
        )

    entry = entries[0]
    if not isinstance(entry, dict):
        return entry
    if entry.get("status") == "cancelled":
        return {"cancelled": True}
    return entry.get("payload")


def namespaced_thread_id(agent: str, tenant: str, user: str, client_thread_id: str) -> str:
    """把前端給的對話鍵放進已驗身分的命名空間，回 checkpointer 用的 `thread_id`。

    格式：`{agent}:{tenant}:{user}:{sha256(client_thread_id).hexdigest()[:16]}`。
    **格式與雜湊算法是相容性契約**：改一點，既有 checkpoint 裡的對話就讀不到，
    也不會報錯。

    為什麼不直接用前端的值：`thread_id` 是 checkpointer 的鍵，直接採用的話，任何通過
    認證的人送別人的 threadId 就能續跑對方的對話。這裡把前端的值只當成不透明的鍵，
    命名空間由伺服器從已驗身分組出來，前端結構上說不出別人的 thread 名。

    雜湊而不是原樣串接：前端的值可能含冒號、可能很長，原樣拼進去會讓分段語意崩掉。

    任一參數空就丟 `ValueError`，**不給預設值**：預設值會讓所有缺身分的呼叫者落進
    同一格命名空間，等於在 fallback 上重建這個函式要防的跨使用者讀取。
    """
    missing = [
        name
        for name, value in (
            ("agent", agent),
            ("tenant", tenant),
            ("user", user),
            ("client_thread_id", client_thread_id),
        )
        if not value
    ]
    if missing:
        raise ValueError(f"namespaced_thread_id 缺少：{', '.join(missing)}")
    key = hashlib.sha256(str(client_thread_id).encode("utf-8")).hexdigest()[:16]
    return f"{agent}:{tenant}:{user}:{key}"


def _scoped_thread_id(agent: str, identity: Mapping[str, Any], client_thread_id: str) -> str:
    """已驗身分缺 tenant 或 user 時回 401，其餘同 `namespaced_thread_id`。"""
    tenant = identity.get("tenant_id")
    user = identity.get("user_id")
    if not tenant or not user:
        raise HTTPException(
            status_code=401,
            detail="Cannot scope conversation: identity lacks tenant or user",
        )
    return namespaced_thread_id(agent, str(tenant), str(user), client_thread_id)


@dataclass(frozen=True)
class AguiAgent:
    """同一個 router 上多掛一個 agent 時，那個 agent 自己的設定。

    `build_copilot_router` 的路徑是寫死的，同一個 prefix 再 include 一條 router 會
    路徑全撞，而 FastAPI 不報錯（先註冊的贏）。另開 prefix 雖能避開，`/info` 卻列不出
    第二個 agent。所以多 agent 用 `extra_agents`，每個 agent 帶自己這一份設定。

    - `verify_thread_binding(identity, client_thread)`：選用的歸屬驗證，跟著 agent 走
      （有的 agent 的 thread 要綁在某個呼叫端擁有的資源上，有的不用）。
    - `get_checkpointer`：給了才有 `/history`。刻意不從 agent 反推：唯讀的保證在於
      `ThreadHistoryReader` 只收 checkpointer、拿不到 agent。
    - `resolve_decisions(form_slots)`：把 state 裡的表單欄位解讀成「已回答的決定」。
      那是領域知識，所以注入。
    """

    get_agent: Callable[[Request], ChatAgent]
    description: str = ""
    verify_thread_binding: Callable[[dict[str, Any], str], Awaitable[None]] | None = None
    get_checkpointer: Callable[[Request], BaseCheckpointSaver[Any]] | None = None
    resolve_decisions: Callable[[dict[str, Any]], list[Any]] | None = None
    # 這個 agent 的宣告。給了，事件帶 `version`、步驟只送 manifest 裡的節點、紀錄記 version
    manifest: Manifest | None = None


def build_copilot_router(
    *,
    get_agent: Callable[[Request], ChatAgent],
    verify_token: Callable[[Request], dict[str, Any]],
    agent_id: str,
    agent_description: str = "",
    get_checkpointer: Callable[[Request], BaseCheckpointSaver[Any]] | None = None,
    callbacks: Sequence[BaseCallbackHandler] = (),
    rate_limit: Callable[[Any], Any] | None = None,  # slowapi 的 limit 裝飾器沒有標型別
    verify_thread_binding: Callable[[dict[str, Any], str], Awaitable[None]] | None = None,
    resolve_decisions: Callable[[dict[str, Any]], list[Any]] | None = None,
    extra_agents: Mapping[str, AguiAgent] | None = None,
    error_message: Callable[[BaseException], str | None] | None = None,
    manifest: Manifest | None = None,
    recording: RecordingConfig | None = None,
    entry_of: Callable[[Request], str | None] | None = None,
    detail_of: DetailOf | None = None,
    sync_endpoint: bool = False,
) -> APIRouter:
    """建出 AG-UI 端點：`GET /info`、`POST /agent/{id}/run`、`GET /agent/{id}/history`，
    `sync_endpoint=True` 時多一條 `POST /agent/{id}/invoke`。

    `/run` 是串流（SSE），`/invoke` 是同步：同一份 body、同一套防護，收完執行核心
    （`dev.chat.core.run_turn`）的事件流後回 `{threadId, runId, text, status, outcome, version,
    traceId, answerId, stepCount, interrupts, error}`。兩者都只轉換核心的事件，不自己跑圖。

    - `get_agent(request)`：回要跑的 agent。
    - `verify_token(request)`：驗不過自己丟 `HTTPException(401)`；驗過回 dict，
      至少要有 `tenant_id`、`user_id`，`user_token` 會原樣轉交給 graph。
    - `agent_id`：`/info` 宣告的 agent 名，也是 `/agent/{id}/run` 的路徑段。
    - `get_checkpointer(request)`：給了才掛 `/history`，沒給該路由回 404。
    - `callbacks`：LangChain callbacks（追蹤用），每一輪原樣傳進 graph 的 config。
      預設空，本層不建任何追蹤。
    - `rate_limit`：套在 `/run` 上的裝飾器。這個端點通常直接對外，限流不該是選配。
    - `verify_thread_binding(identity, client_thread)`：在命名空間化**之前**跑，
      拿到的是前端原樣給的值。命名空間化擋「讀別人的」，綁定驗證擋「寫到別人的東西
      上」：送別人的資源 id 只會拿到自己命名空間下的一條空對話，但那條對話從此掛在
      別人的資源上。不注入就是不驗。
    - `resolve_decisions`：見 `AguiAgent`。
    - `extra_agents`：同一個 prefix 上多掛的 agent，`{agent_id: AguiAgent}`。
    - `error_message(exc)`：`RUN_ERROR.message` 的文字。回字串就用它，回 `None` 用固定
      文字（`RUN_ERROR_MESSAGE`；resume 被拒時 `RESUME_REJECTED_MESSAGE`）。不注入就
      一律固定文字，例外原文只進 log。flow 裡的例外被 `IntentRouter` 接住、只剩訊息
      字串，這裡收到的是包了那個字串的 `RuntimeError`，原本的型別拿不到。

    續跑（body 帶 `resume[]`）的防護，不能關：
    1. 收到的 interruptId 集合要剛好等於 agent `pending_interrupts(thread_id)` 回的
       集合，否則 `RUN_STARTED` → `RUN_ERROR` 並結束，不呼叫 `aresume_events`。沒有
       pending、agent 沒有 `pending_interrupts` 都算對不上。
    2. 同一個 thread_id 的 resume 一次一個（`_ResumeLocks`），鎖從比對包到串流結束。
    3. `RUN_FINISHED` 帶的 interrupt id 換成 `pending_interrupts` 回的值，客戶端回傳的
       才對得上。

    路徑是寫死的，factory 不收 prefix；掛在 app 上時由 `include_router(prefix=...)` 給。

    分派刻意不對稱：只有一個 agent 時，路徑上的 id 對不上仍用那一個（記 warning），
    避免既有客戶端送錯 id 就整個 404；多 agent 時沒有「唯一那個」可退，回 404。

    執行核心的選用參數（都不給時事件與以前逐字相同）：

    - `manifest`：主 agent 的宣告（`dev.manifest.Manifest`）；多掛的 agent 放在 `AguiAgent.manifest`。
      給了才送 STEP 事件、`RUN_STARTED.metadata.version`、`RUN_FINISHED.result` 與 `RUN_ERROR.metadata.stepCount`
    - `recording`：`dev.chat.core.RecordingConfig`，每一輪由核心寫一筆回答（含 version）。取代
      `record_turns`；兩個都接時核心拆掉 `record_turns` 那層，只寫一筆
    - `entry_of(request)`：這一輪從哪個入口來（例：讀請求標頭），記進紀錄、交給 `detail_of`；
      不給或回空時是 `agui`（`/run`）或 `sync`（`/invoke`）
    - `detail_of(identity, entry)`：串流的詳細程度（`dev.chat.core.Detail`）。不給一律 `status`。
      入口用戶端改得了，判斷要看身分
    - `sync_endpoint`：多掛同步的 `/invoke`
    """
    from dev.chat.core import TurnInput, collect_turn, resolve_detail, run_turn  # 核心引用本模組，延到這裡才 import

    registry: dict[str, AguiAgent] = {
        agent_id: AguiAgent(
            get_agent=get_agent,
            description=agent_description or agent_id,
            verify_thread_binding=verify_thread_binding,
            get_checkpointer=get_checkpointer,
            resolve_decisions=resolve_decisions,
            manifest=manifest,
        ),
    }
    for extra_id, spec in (extra_agents or {}).items():
        if extra_id in registry:
            # 靜默覆蓋會讓「我明明註冊了」與「它不在」同時成立
            raise ValueError(f"agent_id 重複註冊：{extra_id}")
        registry[extra_id] = spec

    single_agent_mode = not extra_agents
    error_text = _error_text(error_message)
    router_callbacks = list(callbacks)
    router = APIRouter()

    async def info() -> dict[str, Any]:
        """CopilotKit 連上來的第一個請求。

        `capabilities.interrupts: True` 宣告了，客戶端才走標準的 `outcome.interrupts`
        路徑，而不是舊的 `on_interrupt` 事件。
        """
        return {
            "version": "1",
            "agents": {
                known_id: {
                    "description": spec.description or known_id,
                    "capabilities": {"interrupts": True},
                }
                for known_id, spec in registry.items()
            },
        }

    def resolve(requested: str) -> tuple[str, AguiAgent]:
        spec = registry.get(requested)
        if spec is not None:
            return requested, spec
        if single_agent_mode:
            logger.warning(
                "[AGUI] 路徑上的 agent id 對不上，單 agent 模式照舊使用唯一的那個 | requested={} | actual={}",
                requested,
                agent_id,
            )
            return agent_id, registry[agent_id]
        raise HTTPException(status_code=404, detail=f"Unknown agent: {requested}")

    async def prepare(request: Request, requested_agent_id: str, default_entry: str) -> tuple[TurnInput, dict[str, Any], str | None]:
        """請求 → 核心的輸入。`/run` 與 `/invoke` 共用：同一份 body、同一套防護。"""
        identity = verify_token(request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="request body must be a JSON object")
        resolved_id, spec = resolve(requested_agent_id)

        client_thread = body.get("threadId")
        if not client_thread:
            # 記下實際收到的東西：兩邊都「看起來對」時，只有這行分辨得出來
            logger.warning(
                "[AGUI] threadId 缺失 | agent={} | body keys={}",
                requested_agent_id,
                sorted(body.keys()),
            )
            raise HTTPException(status_code=422, detail="threadId is required")
        client_thread = str(client_thread)

        # 綁定驗證在命名空間化之前：它要的是前端原樣給的值
        if spec.verify_thread_binding is not None:
            await spec.verify_thread_binding(identity, client_thread)

        # 用分派到的 id 而不是主 agent 的 id：否則多 agent 會共用同一個命名空間
        thread_id = _scoped_thread_id(resolved_id, identity, client_thread)
        run_id = str(body.get("runId") or uuid.uuid4())

        agent = spec.get_agent(request)
        resume = extract_resume(body)

        common: dict[str, Any] = {
            "thread_id": thread_id,
            # 前端給的原始對話鍵，由伺服器轉交。thread_id 是雜湊過的，流程裡取不回原值。
            # 有注入 verify_thread_binding 時，這就是剛驗過的那個值；沒有時它只是未經
            # 驗證的不透明鍵，消費端要自己判斷能不能信。
            "binding_ref": client_thread,
            "tenant_id": identity.get("tenant_id"),
            "user_id": identity.get("user_id"),
            "user_token": identity.get("user_token"),
            "app_name": body.get("appName") or "agui",
            "is_disconnected": request.is_disconnected,
            # 前端宣告的「使用者現在在看什麼」與「它自己能執行的工具」。原樣轉交、不可信：
            # 可以描述他在看什麼，不得決定他可以讀什麼。見 client_context / client_tools。
            "client_context": body.get("context"),
            "client_tools": body.get("tools"),
            "callbacks": router_callbacks,
        }
        entry = _entry(request, default_entry)
        turn = TurnInput(
            agent=agent,
            thread_id=thread_id,
            run_id=run_id,
            common=common,
            manifest=spec.manifest,
            recording=recording.resolve(request, identity, entry) if recording is not None else None,
            error_message=error_text,
        )

        if resume is not None:
            logger.info("[AGUI] resume | thread={} | agent={}", thread_id, resolved_id)
            turn.resume = resume
            turn.answered = frozenset(_resume_interrupt_ids(body))
        else:
            # 客戶端執行完工具之後的那一輪：body 裡沒有新的 user 訊息，只多了 tool 訊息。
            # 不分流的話會撈到上一個問題重跑一次，而工具結果被忽略。
            tool_results = _tool_results_after_last_user(body)
            if tool_results:
                logger.info(
                    "[AGUI] run (tool results) | thread={} | agent={} | count={}",
                    thread_id,
                    resolved_id,
                    len(tool_results),
                )
                turn.tool_results = tool_results
            else:
                # 沒有 user 訊息是合法的：那是由 agent 先開口
                try:
                    turn.message, turn.attachments = _last_user_message(body)
                except ValueError as e:
                    raise HTTPException(status_code=422, detail=str(e)) from e
                logger.info(
                    "[AGUI] run | thread={} | agent={} | attachments={}", thread_id, resolved_id, len(turn.attachments)
                )
        return turn, identity, entry

    def _entry(request: Request, default: str) -> str:
        if entry_of is not None:
            try:
                raw = entry_of(request)
                if raw:
                    return str(raw)
            except Exception:  # noqa: BLE001 — 入口取不到只是用預設值
                logger.exception("[AGUI] 取入口失敗，用預設值 | default={}", default)
        return default

    async def run(request: Request, requested_agent_id: str) -> EventSourceResponse:
        turn, identity, entry = await prepare(request, requested_agent_id, "agui")
        turn.detail = await resolve_detail(detail_of, identity, entry)
        # `sep="\n"` 是線材格式的硬需求：sse_starlette 預設 "\r\n"，而 `@ag-ui/client`
        # 只用 /\n\n/ 切事件塊。送 \r\n\r\n 的話整條串流會黏成一塊，要到結束才在
        # JSON.parse 失敗，看起來像內容壞掉而不是格式問題。
        return EventSourceResponse(_encoded(run_turn(turn), error_text), sep="\n")

    async def invoke(request: Request, requested_agent_id: str) -> dict[str, Any]:
        """同步：收完核心的事件流，回最後結果。分級不影響這裡（只回結果，不回步驟內容）。"""
        turn, _, _ = await prepare(request, requested_agent_id, "sync")
        turn.rich = True
        result = await collect_turn(run_turn(turn))
        return {
            "threadId": turn.common["binding_ref"],
            "runId": turn.run_id,
            "text": result.text,
            "status": result.status,
            "outcome": result.outcome,
            "version": result.version,
            "traceId": result.trace_id,
            "answerId": result.answer_id,
            "stepCount": result.step_count,
            "interrupts": result.interrupts,
            "error": result.error,
        }

    run_endpoint: Callable[..., Any] = rate_limit(run) if rate_limit is not None else run
    invoke_endpoint: Callable[..., Any] = rate_limit(invoke) if rate_limit is not None else invoke

    async def history(request: Request, requested_agent_id: str, threadId: str = "") -> dict[str, Any]:  # noqa: N803 — 查詢參數名是線材格式
        """這個 thread 的對話歷史，唯讀。

        權限走與 `run` 相同的兩步、相同的順序（綁定驗證 → 命名空間化）。只做後者的話，
        送別人的資源 id 仍拿得到一條自己命名空間下的空對話；同一份資料不該有兩道
        強度不同的門。

        唯讀是結構保證：這裡拿的是 checkpointer 不是 agent，`ThreadHistoryReader`
        只收 checkpointer，沒有辦法觸發圖的執行。

        回傳 `{threadId, messages, resolvedDecisions, pendingInterrupt}`。
        `resolvedDecisions` 由注入的 `resolve_decisions` 從 state 判斷，不交給前端判。
        """
        identity = verify_token(request)
        resolved_id, spec = resolve(requested_agent_id)

        if spec.get_checkpointer is None:
            raise HTTPException(status_code=404, detail="history is not available for this agent")
        if not threadId:
            raise HTTPException(status_code=422, detail="threadId is required")

        if spec.verify_thread_binding is not None:
            await spec.verify_thread_binding(identity, threadId)
        thread_id = _scoped_thread_id(resolved_id, identity, threadId)

        raw = await ThreadHistoryReader(spec.get_checkpointer(request)).read(thread_id)
        decisions = spec.resolve_decisions(raw["formSlots"]) if spec.resolve_decisions else []
        return {
            "threadId": threadId,
            "messages": raw["messages"],
            "resolvedDecisions": decisions,
            "pendingInterrupt": raw["pendingInterrupt"],
        }

    router.add_api_route("/info", info, methods=["GET"])
    # response_model=None：不讓 FastAPI 從回傳標註推 response model。`run_endpoint` 可能是
    # rate_limit 包出來的 wrapper，FastAPI < 0.123.5 用 wrapper 的 `__globals__` 解析字串
    # 標註（本模組有 `from __future__ import annotations`），找不到 `EventSourceResponse`，
    # `app.openapi()` 丟 PydanticUserError，`/openapi.json` 與 `/docs` 回 500，`/run` 照常。
    # 回傳本來就是 Response，FastAPI 不會替它建 model，明寫 None 輸出的文件不變。
    # 不拿掉標註：標註是給讀程式的人與 mypy 的。`info`、`history` 不會被包，維持推導。
    router.add_api_route(
        "/agent/{requested_agent_id}/run",
        run_endpoint,
        methods=["POST"],
        response_model=None,
    )
    if sync_endpoint:
        router.add_api_route(
            "/agent/{requested_agent_id}/invoke",
            invoke_endpoint,
            methods=["POST"],
            response_model=None,
        )
    router.add_api_route("/agent/{requested_agent_id}/history", history, methods=["GET"])
    return router


def _error_text(custom: Callable[[BaseException], str | None] | None) -> Callable[[BaseException], str]:
    """呼叫端的 `error_message` 加上固定文字的退路。呼叫端自己丟例外也退回固定文字。"""

    def text(exc: BaseException) -> str:
        if custom is not None:
            try:
                chosen = custom(exc)
            except Exception:  # noqa: BLE001 — 注入的函式失敗不能讓錯誤原文外洩，也不能讓串流沒有終結事件
                logger.exception("[AGUI] error_message 失敗，改用固定文字")
                chosen = None
            if isinstance(chosen, str):
                return chosen
        return RESUME_REJECTED_MESSAGE if isinstance(exc, ResumeRejected) else RUN_ERROR_MESSAGE

    return text


def _resume_interrupt_ids(body: dict[str, Any]) -> set[str]:
    """resume 陣列裡客戶端回的 interruptId。非陣列的單值沒有 id，回空集合，比對時一定被拒。"""
    entries = body.get("resume")
    if not isinstance(entries, list):
        return set()
    return {str(e["interruptId"]) for e in entries if isinstance(e, dict) and e.get("interruptId")}


async def _pending_interrupts(agent: ChatAgent, thread_id: str) -> list[str] | None:
    """agent 有 `pending_interrupts` 就問它；沒有回 `None`。"""
    lookup = getattr(agent, "pending_interrupts", None)
    if lookup is None:
        return None
    return list(await lookup(thread_id))


async def _guarded_resume(
    agent: ChatAgent,
    *,
    thread_id: str,
    answered: set[str],
    decision: object,
    common: dict[str, Any],
) -> AsyncIterator[dict[str, Any]]:
    """比對 interruptId，對得上才續跑；鎖從比對包到續跑的串流結束。

    鎖只包比對不包執行的話，兩個請求照樣先後通過比對、各自續跑，寫入跑兩次，而且
    沒有任何錯誤訊息。所以這裡是 generator：串流結束、丟例外或被取消時才離開 `async with`。
    """
    async with _RESUME_LOCKS.for_key(thread_id):
        pending = await _pending_interrupts(agent, thread_id)
        if not pending or set(pending) != answered:
            logger.warning(
                "[AGUI] resume 對不上正在等的卡片，拒絕 | thread={} | pending={} | answered={}",
                thread_id,
                pending,
                sorted(answered),
            )
            raise ResumeRejected
        async for item in agent.aresume_events(decision=decision, **common):
            yield item


async def _with_interrupt_ids(
    events: AsyncIterator[BaseEvent],
    agent: ChatAgent,
    *,
    thread_id: str,
) -> AsyncIterator[BaseEvent]:
    """`RUN_FINISHED{outcome: interrupt}` 的 id 換成 LangGraph 的 `Interrupt.id`。

    `to_agui_events` 是純函式，拿不到 checkpoint，只能給一個隨機 id；客戶端回傳的
    是這個 id，不換的話續跑的比對永遠對不上。agent 沒有 `pending_interrupts`、或數量
    對不上時保留原值並記 warning：續跑會被拒，比拿錯的 id 去對好查。
    """
    async for event in events:
        outcome = getattr(event, "outcome", None)
        if isinstance(event, RunFinishedEvent) and isinstance(outcome, RunFinishedInterruptOutcome):
            try:
                ids = await _pending_interrupts(agent, thread_id)
            except Exception:  # noqa: BLE001 — 讀不到 id 時卡片照送，續跑會被比對擋下
                logger.exception("[AGUI] 讀 pending interrupts 失敗 | thread={}", thread_id)
                ids = None
            if ids is not None and len(ids) == len(outcome.interrupts):
                interrupts = [i.model_copy(update={"id": new_id}) for i, new_id in zip(outcome.interrupts, ids)]
                event = event.model_copy(update={"outcome": outcome.model_copy(update={"interrupts": interrupts})})
            else:
                logger.warning(
                    "[AGUI] interrupt id 換不了，保留原值 | thread={} | pending={} | sent={}",
                    thread_id,
                    ids,
                    len(outcome.interrupts),
                )
        yield event


def _tool_results_after_last_user(body: dict[str, Any]) -> list[dict[str, str]]:
    """這一輪客戶端回來的工具結果：最後一則 user 訊息之後的所有 tool 訊息。

    不是只取最後一則：一輪可以有多個工具呼叫，只取一則的話其他結果會消失，
    LLM 下一輪會等一個永遠不來的回覆。切在最後一則 user 之後：AG-UI 每個 run 都送
    整串歷史，更早輪次的 tool 訊息已經在 checkpointer 裡了。
    """
    msgs = body.get("messages") or []
    start = 0
    for i, m in enumerate(msgs):
        if m.get("role") == "user":
            start = i + 1
    out: list[dict[str, str]] = []
    for m in msgs[start:]:
        if m.get("role") != "tool":
            continue
        call_id = m.get("toolCallId") or m.get("tool_call_id")
        if not call_id:
            continue
        content = m.get("content")
        out.append(
            {
                "tool_call_id": str(call_id),
                "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            }
        )
    return out


def _last_user_message(body: dict[str, Any]) -> tuple[str, tuple[Attachment, ...]]:
    """這一輪要處理的使用者訊息：最後一則 user 訊息（歷史在 checkpointer 裡）的文字與附檔。

    content 陣列的格式不對時丟 `ValueError`，見 `split_user_content`。
    """
    for m in reversed(body.get("messages") or []):
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, list):
                return split_user_content(content)
            return (content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)), ()
    return "", ()
