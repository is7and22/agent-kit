"""ReAct 迴圈建在 LangChain `create_agent` 上；kit 自己的迴圈行為寫成一個 middleware。

`build_react_subgraph`（`dev.chat.flow_builders`）與 `build_react_open_exit`（`dev.chat.open_exit`）
都從這裡拿迴圈。迴圈本身（模型節點 `model`、工具節點 `tools`、判斷要不要呼叫工具的邊）是
`create_agent` 的；kit 只加治理層：

| 行為 | 放在哪裡 |
|---|---|
| 系統提示詞每輪補在最前面，前端宣告的「使用者在看什麼」接在後面 | `awrap_model_call` |
| 前端工具每輪重新綁（開放出口不綁） | `awrap_model_call` |
| 模型喊了沒綁的工具，從回覆拿掉（開放出口；含 content block 裡的） | `awrap_model_call` |
| `Prompt` 的 trace metadata（提示詞名稱與 sha） | `awrap_model_call` |
| 開放出口的模型 token 不串流 | `awrap_model_call` 給模型呼叫加 `nostream` 標籤 |
| 只有前端工具的呼叫：這一輪結束，交給 AG-UI | `after_model` 跳到結束 |
| 撞到上限類 middleware：不丟錯，用已有的結果做一次不綁工具的收尾呼叫 | `after_agent` |
| 呼叫端的 middleware 改了這次送給模型的內容（裁剪）：記結果 `context_trimmed` | 最內層的 `kit_sent_context.awrap_model_call` |

呼叫端的 middleware（`middleware=`）排在 kit 的後面：kit 的 `awrap_model_call` 在最外層，
`after_model` 最後跑，`after_agent` 最後跑。kit 不預設任何上限或裁剪。

## 上下文管理在子圖裡只能改送出的內容

子圖裡允許只改這次送給模型的內容、不改 state 的 middleware（例 LangChain 的
`ContextEditingMiddleware` 配 `ClearToolUsesEdit`，或自己寫只改 `request` 的 `wrap_model_call`）。
存起來的對話與紀錄照原文。會改 state 的（`SummarizationMiddleware` 用 `RemoveMessage` 換掉前文）
在建構時擋：子圖的刪除傳不到外層。輪與輪之間的摘要與整段對話上限掛在外層，見 `dev.chat.thread_context`。

裁剪有沒有起作用由最內層的 kit middleware 比對「送出的訊息」與 state 的訊息：同一個 id 的內容或
工具呼叫不同、或 state 有的訊息沒送出，就發 `CONTEXT_TRIMMED_EVENT`（LangChain custom event），
`dev.chat.turn_timing` 把它記成模型節點這一步的結果 `context_trimmed`（同一輪只記第一次）。只多送訊息不算裁剪；
反過來，任何換掉送出內容的修改都算（例 只遮個資的 `wrap_model_call` 也會記成 `context_trimmed`）。
"""
from __future__ import annotations

import copy
import functools
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, cast

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelCallLimitMiddleware,
    ModelRequest,
    ModelResponse,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
)
from langchain.agents.middleware.types import ExtendedModelResponse, hook_config
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage, SystemMessage
from langchain_core.runnables.config import ensure_config, var_child_runnable_config
from langchain_core.tools import BaseTool
from langgraph.constants import TAG_NOSTREAM
from loguru import logger
from typing_extensions import NotRequired

from dev.chat.client_context import render_client_context
from dev.chat.client_tools import parse_client_tools
from dev.chat.declare import llm_reply_node
from dev.prompts import Prompt, RenderedPrompt

#: kit middleware 的名字，也是它節點名的前綴（`kit_loop.after_model`、`kit_loop.after_agent`）
KIT_MIDDLEWARE = "kit_loop"
#: create_agent 的模型與工具節點名
MODEL_NODE = "model"
TOOLS_NODE = "tools"
#: kit 最內層的 middleware（只看送出的內容，沒有節點）
KIT_SENT_CONTEXT = "kit_sent_context"
#: 送出的內容被裁剪時發的 custom event 名
CONTEXT_TRIMMED_EVENT = "kit_context_trimmed"
#: kit 自己的節點
KIT_AFTER_MODEL = f"{KIT_MIDDLEWARE}.after_model"
KIT_AFTER_AGENT = f"{KIT_MIDDLEWARE}.after_agent"
#: 上限 middleware 擋下迴圈時塞的假回覆上的標記（`response_metadata`）。`after_agent` 只認這個：
#: 呼叫端別的 middleware 自己產生的回覆（擋輸入的拒絕、遮蔽過的回答）沒有它，不會被換掉
LIMIT_PENDING = "kit_loop_limit_pending"
#: 會「撞到上限就結束迴圈」的 LangChain middleware（`exit_behavior="end"` 時）
_LIMIT_MIDDLEWARE: tuple[type[AgentMiddleware[Any, Any, Any]], ...] = (ModelCallLimitMiddleware, ToolCallLimitMiddleware)
#: 收尾回答上的標記（`response_metadata`）：值是 `limit_reached`
LIMIT_MARK = "kit_loop_limit"

#: LangChain middleware 節點的名字：`<middleware 名>.<hook>`
_MIDDLEWARE_NODE = re.compile(r"^(?P<middleware>.+)\.(?P<hook>before_agent|before_model|after_model|after_agent)$")


#: 上限類 middleware 擋下迴圈（`exit_behavior="end"`）
LIMIT_REACHED = "limit_reached"
#: 工具呼叫上限擋下個別呼叫、迴圈繼續（`ToolCallLimitMiddleware` 的 `exit_behavior="continue"`）
TOOL_LIMITED = "tool_limited"
#: 前文被摘要或裁掉
CONTEXT_TRIMMED = "context_trimmed"
#: 整段對話到上限（外層的 `dev.chat.thread_context.ThreadTurnLimit`）。跟 `LIMIT_REACHED`（這一題查太多）分開；
#: 這一輪的 outcome 兩者都記 `limit_reached`
THREAD_LIMIT_REACHED = "thread_limit_reached"
#: 這一輪撞到的上限是哪一種都算 `limit_reached` 的結果
LIMIT_EFFECTS = frozenset({LIMIT_REACHED, THREAD_LIMIT_REACHED})


def middleware_of(node_name: str) -> tuple[str, str] | None:
    """節點名是 LangChain middleware 節點（或 `dev.chat.thread_context` 的外層節點）時回（middleware 名, hook），否則 None。"""
    m = _MIDDLEWARE_NODE.match(node_name)
    return (m["middleware"], m["hook"]) if m else None


def _jumped_to_end(out: Mapping[str, Any]) -> bool:
    return out.get("jump_to") == "end"


def middleware_effect(node_name: str, outputs: Any) -> str | None:
    """LangChain 常用 middleware 的節點這一步有沒有起作用；有就回結果種類，沒有或不認得回 None。

    只認得 kit 有結果文字的那幾個（文字在 `dev.manifest.framework.EFFECT_LABELS`，有測試對兩邊的 id）。
    節點名的最後一段是 `<middleware 名>.<hook>`；`ToolCallLimitMiddleware` 指定工具時名字是
    `ToolCallLimitMiddleware[<工具>]`，所以比前綴。
    """
    found = middleware_of(node_name.rsplit("/", 1)[-1].rsplit(":", 1)[-1])
    if found is None or not isinstance(outputs, Mapping):
        return None
    middleware, hook = found
    if middleware.startswith("ModelCallLimitMiddleware") and hook == "before_model":
        return LIMIT_REACHED if _jumped_to_end(outputs) else None
    if middleware.startswith("ToolCallLimitMiddleware") and hook == "after_model":
        if _jumped_to_end(outputs):
            return LIMIT_REACHED
        return TOOL_LIMITED if outputs.get("messages") else None
    if middleware.startswith("SummarizationMiddleware") and hook in ("before_model", "before_agent"):
        return CONTEXT_TRIMMED if outputs.get("messages") else None
    if middleware == "ThreadTurnLimit" and hook == "before_agent":
        # 外層的整段對話上限（`dev.chat.thread_context`）：撞到時回收尾句
        return THREAD_LIMIT_REACHED if outputs.get("messages") else None
    return None


def tool_calls_of(inputs: Any) -> list[tuple[str, Mapping[str, Any]]]:
    """工具節點這一步要跑的工具呼叫（工具名, 參數）。create_agent 一個呼叫送一次（`Send("tools", [call])`）。"""
    if not isinstance(inputs, list):
        return []
    out: list[tuple[str, Mapping[str, Any]]] = []
    for call in inputs:
        if isinstance(call, Mapping) and call.get("type") == "tool_call" and isinstance(call.get("name"), str):
            args = call.get("args")
            out.append((call["name"], args if isinstance(args, Mapping) else {}))
    return out


class ChatAgentState(AgentState):
    """create_agent 的 state：`AgentState` 加上 `ChatState` 的其他欄位。

    子圖只讀得到自己 schema 裡有的欄位；少了這些，`client_context`、`client_tools` 在迴圈裡
    靜默變成空的，不會報錯。欄位與 `dev.chat.state.ChatState` 相同（有測試對）。
    """

    intent: NotRequired[str]
    confidence: NotRequired[float]
    active_flow: NotRequired[str | None]
    form_slots: NotRequired[dict | None]
    intercepted_reply: NotRequired[str | None]
    user_id: NotRequired[str | None]
    thread_id: NotRequired[str | None]
    tenant_id: NotRequired[str | None]
    agent_initiated: NotRequired[bool | None]
    client_context: NotRequired[list | None]
    client_tools: NotRequired[list | None]
    confirmed_client_tool_call_ids: NotRequired[list | None]
    sent_client_tool_call_ids: NotRequired[list | None]
    thread_turns: NotRequired[int | None]
    thread_limit_hit: NotRequired[bool | None]


def _calls(message: Any) -> list[dict[str, Any]]:
    return list(getattr(message, "tool_calls", None) or [])  # 動態取值：LangChain 的 message 可能是 dict 或物件


def _last_human(messages: Sequence[AnyMessage]) -> int:
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            return i
    return -1


class KitLoopMiddleware(AgentMiddleware[ChatAgentState, Any, Any]):
    """kit 的迴圈行為。見模組 docstring 的表。不直接給呼叫端用，由 `build_react_loop` 掛上。"""

    state_schema = ChatAgentState

    def __init__(
        self,
        *,
        llm: BaseChatModel,
        system_prompt: str | Prompt | RenderedPrompt,
        server_tools: Sequence[BaseTool],
        client_tools: bool,
        stream: bool,
        name_for_log: str,
    ) -> None:
        super().__init__()
        if isinstance(system_prompt, Prompt):
            system_prompt = system_prompt.render()   # 有變數沒代入就在建構時 raise，不等到第一輪
        self._trace_metadata = dict(system_prompt.metadata) if isinstance(system_prompt, RenderedPrompt) else {}
        self._prompt_text: str = system_prompt.text if isinstance(system_prompt, RenderedPrompt) else system_prompt
        self._llm = llm
        self._server_names = {t.name for t in server_tools}
        self._client_tools = client_tools
        self._stream = stream
        self._log = name_for_log

    @property
    def name(self) -> str:
        return KIT_MIDDLEWARE

    # ── 模型呼叫 ──────────────────────────────────────────────────
    def _system(self, messages: Sequence[AnyMessage], state: Mapping[str, Any]) -> SystemMessage | None:
        if messages and isinstance(messages[0], SystemMessage):
            return None
        # 用戶端宣告的「使用者現在在看什麼」每一輪重新渲染：使用者會切換畫面。
        # 它是不可信輸入，渲染器刻意是純函式，見 `dev.chat.client_context`。
        extra = render_client_context(state.get("client_context"))
        return SystemMessage(content=f"{self._prompt_text}\n\n{extra}" if extra else self._prompt_text)

    @contextmanager
    def _scope(self) -> Iterator[None]:
        """這段裡的模型呼叫帶提示詞指紋（trace metadata），開放出口另帶 `nostream` 標籤。

        create_agent 自己 `bind_tools` 再呼叫模型，不經呼叫端給的 Runnable，所以 metadata 與標籤
        從目前的 runnable config 帶進去（`ensure_config` 讀的就是這個 context）。
        """
        if not self._trace_metadata and self._stream:
            yield
            return
        config = ensure_config()
        if self._trace_metadata:
            config["metadata"] = {**(config.get("metadata") or {}), **self._trace_metadata}
        if not self._stream:
            config["tags"] = [*(config.get("tags") or []), TAG_NOSTREAM]
        token = var_child_runnable_config.set(config)
        try:
            yield
        finally:
            var_child_runnable_config.reset(token)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        state = request.state or {}
        # 用戶端宣告的工具每一輪重新綁：嵌入點會掛載與卸載，這一輪有的工具下一輪可能沒有
        client_decls = parse_client_tools(cast("list[Any] | None", state.get("client_tools"))) if self._client_tools else []
        request = request.override(
            system_message=self._system(request.messages, state),
            tools=[*request.tools, *client_decls],
        )
        with self._scope():
            result = await handler(request)
        response = result.model_response if isinstance(result, ExtendedModelResponse) else result
        messages = [self._fix(m) for m in response.result]
        logger.debug(
            f"[Flow:{self._log}] model → tool_calls={sum(len(_calls(m)) for m in messages)}"
            + (f" | client_tools={len(client_decls)}" if client_decls else "")
        )
        fixed = ModelResponse(result=messages, structured_response=response.structured_response)
        if isinstance(result, ExtendedModelResponse):
            return ExtendedModelResponse(model_response=fixed, command=result.command)
        return fixed

    def _fix(self, message: Any) -> Any:
        """開放出口（不綁用戶端工具）拿掉模型喊的未綁定工具。"""
        if isinstance(message, AIMessage) and not self._client_tools:
            return drop_unknown_calls(message, self._server_names, self._log)
        return message

    # ── 前端工具：這一輪結束 ──────────────────────────────────────
    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state: ChatAgentState, runtime: Any) -> dict[str, Any] | None:
        """模型只要求前端工具（沒有伺服器工具）時跳到結束。

        create_agent 預設把每個工具呼叫送進 `ToolNode`，前端工具沒有 Python 實作（理由見
        `dev.chat.client_tools`）。所以前端的呼叫讓這一輪**結束**，由 SSE 層翻成 AG-UI 的
        `TOOL_CALL_*` 送給前端；前端執行完帶著結果開新的一輪。

        同一則有兩種時照常進 `ToolNode`：伺服器那邊在同一輪內完成，前端那個呼叫拿到「不是
        可用工具」的結果，回到模型後模型會重新要求它。反過來會讓伺服器那個呼叫永遠沒有結果。
        """
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        calls = _calls(last)
        if calls and not ({c.get("name") for c in calls} & self._server_names):
            return {"jump_to": "end"}
        return None

    # ── 上限：收尾呼叫 ────────────────────────────────────────────
    async def aafter_agent(self, state: ChatAgentState, runtime: Any) -> dict[str, Any] | None:
        """迴圈被上限類 middleware 擋下時，用已有的結果做一次不綁工具的收尾呼叫。

        上限類 middleware（`ModelCallLimitMiddleware`、`ToolCallLimitMiddleware` 的
        `exit_behavior="end"`）撞到時不呼叫模型，塞一則說明撞到上限的假回覆再結束迴圈。那則
        不得送給使用者，也不進回答：換成收尾呼叫的回答（同一個位置，原來那則拿掉）。
        只認 `LIMIT_PENDING` 標記（`_mark_limit_replies` 打的）：呼叫端別的 middleware 自己產生的
        回覆（擋輸入的拒絕、遮蔽過的回答）原樣留著，不會被換掉。

        收尾呼叫不經 `model` 節點，所以上限不計它；它的耗時與 token 記在本節點。失敗時照一般
        錯誤處理，不重試。
        """
        messages = list(state.get("messages") or [])
        start = _last_human(messages) + 1
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or len(messages) <= start or not last.response_metadata.get(LIMIT_PENDING):
            return None
        logger.info(f"[Flow:{self._log}] 迴圈被上限擋下，用已有的結果收尾：{str(last.content)[:120]!r}")
        history = messages[:-1]
        system = self._system(history, state)
        prompt = [system, *history] if system is not None else history
        with self._scope():
            answer = await self._llm.ainvoke(prompt)
        # 沒綁工具，模型照歷史仍可能喊工具：連 content block 與 additional_kwargs 一起拿掉
        answer = drop_unknown_calls(answer, set(), self._log)
        answer = answer.model_copy(
            update={"response_metadata": {**answer.response_metadata, LIMIT_MARK: LIMIT_REACHED}, "tool_calls": []}
        )
        removed: list[Any] = [RemoveMessage(id=last.id)] if last.id else []
        return {"messages": [*removed, answer]}


def _identity(message: Any) -> tuple[Any, Any]:
    return getattr(message, "content", None), _calls(message)  # 動態取值：LangChain 的 message 可能是 dict 或物件


def sent_context_trimmed(sent: Sequence[Any], stored: Sequence[Any]) -> bool:
    """送出的訊息跟 state 的不同：state 有 id 的訊息沒送出，或同一個 id 的內容、工具呼叫不同。

    只多送訊息不算；沒有 id 的訊息比不出來，跳過。"""
    by_id = {m.id: m for m in sent if getattr(m, "id", None)}  # 動態取值：同上
    for m in stored:
        mid = getattr(m, "id", None)  # 動態取值：同上
        if not mid:
            continue
        s = by_id.get(mid)
        if s is None or _identity(s) != _identity(m):
            return True
    return False


class _SentContextMiddleware(AgentMiddleware[ChatAgentState, Any, Any]):
    """最內層：看呼叫端的 middleware 改完之後真的送出的訊息，有裁剪就發 `CONTEXT_TRIMMED_EVENT`。

    只讀 request，不改任何東西；只有 `awrap_model_call`，所以圖上沒有它的節點。"""

    @property
    def name(self) -> str:
        return KIT_SENT_CONTEXT

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        stored = (request.state or {}).get("messages") or []
        if sent_context_trimmed(request.messages, stored):
            await adispatch_custom_event(
                CONTEXT_TRIMMED_EVENT, {"sent": len(request.messages), "stored": len(stored)}
            )
        return await handler(request)


class _StreamingKitLoopMiddleware(KitLoopMiddleware):
    """子圖用：收尾呼叫的 token 與模型節點一樣串給使用者。"""

    @llm_reply_node
    async def aafter_agent(self, state: ChatAgentState, runtime: Any) -> dict[str, Any] | None:
        return await super().aafter_agent(state, runtime)


def drop_unknown_calls(response: AIMessage, known: set[str], name_for_log: str) -> AIMessage:
    """拿掉不在 `known` 裡的工具呼叫。都認得就原樣回傳。"""
    calls = _calls(response)
    kept = [c for c in calls if c.get("name") in known]
    if len(kept) == len(calls):
        return response
    dropped = sorted({str(c.get("name")) for c in calls} - known)
    logger.warning(f"[Flow:{name_for_log}] 模型呼叫了沒綁定的工具，已拿掉：{dropped}")
    kwargs = {k: v for k, v in response.additional_kwargs.items() if k != "tool_calls"}
    update: dict[str, Any] = {"tool_calls": kept, "additional_kwargs": kwargs}
    if isinstance(response.content, list):
        # 部分 provider 的呼叫同時放在 content 的 block 裡（`tool_use`、`function_call`），一併拿掉，
        # 不然下一輪 provider 會報「呼叫沒有對應的結果」
        gone = {c.get("id") for c in calls} - {c.get("id") for c in kept}
        update["content"] = [
            b for b in response.content
            if not (isinstance(b, dict) and b.get("type") in ("tool_use", "function_call")
                    and (b.get("id") in gone or b.get("call_id") in gone))
        ]
    return response.model_copy(update=update)


def build_react_loop(
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str | Prompt | RenderedPrompt,
    middleware: Sequence[AgentMiddleware],
    client_tools: bool,
    stream: bool,
    name_for_log: str,
) -> Any:
    """create_agent ＋ kit middleware ＋ 呼叫端 middleware，回已編譯圖。

    `stream=True`：模型節點與收尾節點貼 `@llm_reply_node`，token 串給使用者。
    `stream=False`：模型呼叫帶 `nostream` 標籤，`IntentRouter` 的白名單即使同名也不放行。
    """
    kit_cls = _StreamingKitLoopMiddleware if stream else KitLoopMiddleware
    kit = kit_cls(
        llm=llm,
        system_prompt=system_prompt,
        server_tools=tools,
        client_tools=client_tools,
        stream=stream,
        name_for_log=name_for_log,
    )
    names = [m.name for m in middleware]
    for reserved in (KIT_MIDDLEWARE, KIT_SENT_CONTEXT):
        if reserved in names:
            raise ValueError(f"middleware 名 {reserved!r} 是 kit 自己用的")
    for m in middleware:
        _refuse_silently_broken(m)
    # create_agent 的型別把 middleware 的狀態型別綁成 AgentState；kit 的是它的子型別，執行期由 state_schema 合併
    # kit 的探針排最後＝`wrap_model_call` 的最內層：看得到呼叫端改完之後真的送出的內容
    stack: list[AgentMiddleware[Any, Any, Any]] = [
        kit, *(_mark_limit_replies(m) for m in middleware), _SentContextMiddleware()
    ]
    graph = create_agent(llm, list(tools), middleware=stack, state_schema=ChatAgentState)
    if stream:
        llm_reply_node(model_function(graph))
    return graph


def _refuse_silently_broken(middleware: AgentMiddleware[Any, Any, Any]) -> None:
    """在 flow 子圖裡不報錯、只是靜默失效的設定，建構時擋下。

    - 上限的 `thread_limit`：計數放在迴圈自己的 state，子圖跨輪不留，每輪都從 0 算
    - `SummarizationMiddleware`：它用 `RemoveMessage(REMOVE_ALL)` 換掉前文，這個刪除不會傳到外層圖，
      外層的對話歷史只多出一則英文摘要（以使用者訊息的身分），前文一則也沒少

    兩者的外層掛法見 `dev.chat.thread_context`。
    """
    if isinstance(middleware, _LIMIT_MIDDLEWARE) and getattr(middleware, "thread_limit", None) is not None:
        raise ValueError(
            f"{middleware.name} 的 thread_limit 在 flow 子圖裡不會生效（計數跨輪不留）；同一輪的上限用 run_limit，"
            "整段對話的上限掛在外層：ThreadContext(turn_limit=ThreadTurnLimit(...))（dev.chat.thread_context），"
            "IntentRouter 用 thread_context= 參數"
        )
    if isinstance(middleware, SummarizationMiddleware):
        raise ValueError(
            "SummarizationMiddleware 在 flow 子圖裡刪不掉外層的對話歷史，只會多出一則摘要；"
            "對話摘要掛在外層：ThreadContext(summarization=...)（dev.chat.thread_context），"
            "IntentRouter 用 thread_context= 參數。子圖裡只能掛只改送出內容的裁剪（例 ContextEditingMiddleware）"
        )


def _mark(result: Any) -> Any:
    """hook 的回傳有 `jump_to: end` 時，替其中的 AIMessage 打上 `LIMIT_PENDING`。"""
    if not isinstance(result, dict) or result.get("jump_to") != "end":
        return result
    messages = [
        m.model_copy(update={"response_metadata": {**m.response_metadata, LIMIT_PENDING: True}})
        if isinstance(m, AIMessage) else m
        for m in result.get("messages") or ()
    ]
    return {**result, "messages": messages}


def _mark_limit_replies(middleware: AgentMiddleware[Any, Any, Any]) -> AgentMiddleware[Any, Any, Any]:
    """上限 middleware 複製一份，hook 包一層替它塞的假回覆打標記；別的 middleware 原樣回傳。

    create_agent 從實例取 hook（`m.abefore_model`），能否跳轉從類別讀，所以包在複製的實例上就好，
    呼叫端手上的那個實例不動。"""
    if not isinstance(middleware, _LIMIT_MIDDLEWARE):
        return middleware
    marked = copy.copy(middleware)
    for hook in ("before_model", "after_model"):
        sync, async_ = getattr(marked, hook), getattr(marked, f"a{hook}")

        def wrap_sync(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            def run(*args: Any, **kwargs: Any) -> Any:
                return _mark(fn(*args, **kwargs))
            return run

        def wrap_async(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            @functools.wraps(fn)
            async def run(*args: Any, **kwargs: Any) -> Any:
                return _mark(await fn(*args, **kwargs))
            return run

        setattr(marked, hook, wrap_sync(sync))
        setattr(marked, f"a{hook}", wrap_async(async_))
    return marked


def model_function(graph: Any) -> Callable[..., Any]:
    """create_agent 圖上模型節點的函式（宣告貼在它上面）。"""
    bound = graph.builder.nodes[MODEL_NODE].runnable
    fn = getattr(bound, "afunc", None) or getattr(bound, "func", None)  # 動態取值：RunnableCallable 才有
    if fn is None:
        raise RuntimeError("create_agent 的模型節點不是 RunnableCallable，kit 貼不上宣告")
    return fn


__all__ = [
    "KIT_AFTER_AGENT",
    "KIT_AFTER_MODEL",
    "KIT_MIDDLEWARE",
    "LIMIT_MARK",
    "CONTEXT_TRIMMED",
    "CONTEXT_TRIMMED_EVENT",
    "KIT_SENT_CONTEXT",
    "LIMIT_EFFECTS",
    "LIMIT_REACHED",
    "THREAD_LIMIT_REACHED",
    "TOOL_LIMITED",
    "MODEL_NODE",
    "TOOLS_NODE",
    "ChatAgentState",
    "KitLoopMiddleware",
    "build_react_loop",
    "drop_unknown_calls",
    "middleware_effect",
    "middleware_of",
    "tool_calls_of",
    "model_function",
    "sent_context_trimmed",
]
