"""MCP 入口：把執行核心包成 MCP 工具的處理函式。本模組不 import `mcp` 套件，傳輸由呼叫端負責。

    from dev.chat.mcp_entry import progress_from_context, run_mcp_turn

    @server.tool()
    async def ask(question: str, thread: str, ctx: Context) -> str:
        identity = verify(ctx)                              # 項目自己驗身分
        token, send = progress_from_context(ctx)
        result = await run_mcp_turn(
            agent, agent_id="assistant", identity=identity, client_thread_id=thread, message=question,
            manifest=manifest, recording=TurnRecording(store, VERSION, identity["role"], trace_id, "mcp"),
            progress_token=token, send_progress=send,
        )
        return result.text

## 進度通知

呼叫端帶了 `progressToken` 才送：每個 `STEP_STARTED`、`STEP_FINISHED` 送一則
`notifications/progress`，`progress` 從 1 起逐則加 1，`message` 是 `<stepName> started`、
`<stepName> <status>`（節點 id，不帶標籤；`status` 取自事件的 `metadata`）。一輪結束後不再送。沒帶就一則都不送。

本入口不受分級影響：只送進度，最後回答案文字。目前只收新訊息，不收續答（中斷時 `TurnResult.interrupts`
有那張卡片，續答走串流或同步入口）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ag_ui.core import BaseEvent, StepFinishedEvent, StepStartedEvent
from loguru import logger

from dev.chat.agui import namespaced_thread_id
from dev.chat.attachments import Attachment
from dev.chat.core import TurnInput, TurnRecording, TurnResult, collect_turn, run_turn

if TYPE_CHECKING:
    from langchain_core.callbacks import BaseCallbackHandler

    from dev.chat.agui import ChatAgent
    from dev.manifest import Manifest

ProgressToken = str | int
SendProgress = Callable[[ProgressToken, float, str], Awaitable[None]]

MCP_ENTRY = "mcp"


async def run_mcp_turn(
    agent: ChatAgent,
    *,
    agent_id: str,
    identity: Mapping[str, Any],
    client_thread_id: str,
    message: str,
    manifest: Manifest | None = None,
    recording: TurnRecording | None = None,
    progress_token: ProgressToken | None = None,
    send_progress: SendProgress | None = None,
    callbacks: Sequence[BaseCallbackHandler] = (),
    run_id: str | None = None,
    attachments: Sequence[Attachment] = (),
) -> TurnResult:
    """跑一輪並回最後結果。`identity` 至少要有 `tenant_id`、`user_id`（與對話端點同一套命名空間）。

    `message` 是提問文字。工具收得到檔案時放 `attachments`，不要塞進 `message`；手上是 AG-UI 的
    content 陣列時用 `dev.chat.attachments.split_user_content` 拆。
    """
    tenant, user = identity.get("tenant_id"), identity.get("user_id")
    if not tenant or not user:
        raise ValueError("已驗身分缺 tenant_id 或 user_id，無法定出對話命名空間")
    thread_id = namespaced_thread_id(agent_id, str(tenant or ""), str(user or ""), client_thread_id)
    turn = TurnInput(
        agent=agent,
        thread_id=thread_id,
        run_id=run_id or f"mcp-{uuid.uuid4().hex}",
        common={
            "thread_id": thread_id,
            "binding_ref": client_thread_id,
            "tenant_id": tenant,
            "user_id": user,
            "user_token": identity.get("user_token"),
            "app_name": MCP_ENTRY,
            "is_disconnected": None,
            "client_context": None,
            "client_tools": None,
            "callbacks": list(callbacks),
        },
        message=message,
        attachments=tuple(attachments),
        manifest=manifest,
        recording=recording,
        rich=True,
    )
    reporter = _Progress(progress_token, send_progress)
    try:
        return await collect_turn(reporter.relay(run_turn(turn)))
    finally:
        reporter.closed = True


class _Progress:
    """把 STEP 事件轉成進度通知；`closed` 之後不再送。"""

    def __init__(self, token: ProgressToken | None, send: SendProgress | None) -> None:
        self.token = token
        self.send = send
        self.progress = 0
        self.closed = False

    async def relay(self, events: AsyncIterator[BaseEvent]) -> AsyncIterator[BaseEvent]:
        async for event in events:
            await self._notify(event)
            yield event

    async def _notify(self, event: BaseEvent) -> None:
        if self.token is None or self.send is None or self.closed:
            return
        if isinstance(event, StepStartedEvent):
            text = f"{event.step_name} started"
        elif isinstance(event, StepFinishedEvent):
            text = f"{event.step_name} {(event.metadata or {}).get('status', 'finished')}"
        else:
            return
        self.progress += 1
        try:
            await self.send(self.token, float(self.progress), text)
        except Exception:  # noqa: BLE001 — 進度送不出去不能讓這一輪失敗
            logger.exception("[mcp] 進度通知送不出去 | progress={}", self.progress)


def progress_from_context(ctx: Any) -> tuple[ProgressToken | None, SendProgress | None]:
    """從 MCP Python SDK 的工具 `Context` 取 `progressToken` 與送通知的函式；沒帶 token 回 `(None, None)`。

    只用到 `ctx.request_context.meta` 與 `ctx.session.send_progress_notification`，不 import `mcp` 套件。
    meta 兩種形狀都讀：SDK v2 是 dict、鍵 `progress_token`（也收 `progressToken`）；舊版是物件、屬性
    `progressToken`。Context 不在請求中（SDK v2 取屬性會丟 `ValueError`）也當作沒帶 token。
    """
    request_context = _attr(ctx, "request_context")  # 動態取值：MCP SDK 的 Context
    token = _token_from_meta(_attr(request_context, "meta"))  # 動態取值：MCP SDK 的 RequestContext
    session = _attr(ctx, "session")  # 動態取值：MCP SDK 的 Context
    if token is None or session is None:
        return None, None

    async def send(progress_token: ProgressToken, progress: float, message: str) -> None:
        await session.send_progress_notification(progress_token=progress_token, progress=progress, message=message)

    return token, send


def _attr(obj: Any, name: str) -> Any:
    """取屬性；沒有或 property 丟例外都回 None（SDK v2 的 Context 在請求外丟 `ValueError`）。"""
    if obj is None:
        return None
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001 — 讀不到進度資訊照「不送通知」處理，不讓工具呼叫失敗
        return None


def _token_from_meta(meta: Any) -> ProgressToken | None:
    """meta 為 Mapping 時讀 `progress_token`／`progressToken` 鍵，否則讀 `progressToken` 屬性；bool 不算。"""
    if isinstance(meta, Mapping):
        token = meta.get("progress_token")
        if token is None:
            token = meta.get("progressToken")
    else:
        token = _attr(meta, "progressToken")
    if isinstance(token, bool) or not isinstance(token, str | int):
        return None
    return token


__all__ = ["MCP_ENTRY", "ProgressToken", "SendProgress", "progress_from_context", "run_mcp_turn"]
