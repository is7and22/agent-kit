"""IntentRouter：Routing pattern 的通用意圖路由器。

分類使用者意圖，路由到**預先定義**的 flow subgraph。它接收 flows、default_flow、
分類器等建構參數，不屬於任何特定領域；真正的「agent」是呼叫端組裝出來的產品。

架構：
    START → [thread_context] → intercept_turn → classify_intent → (flow subgraph) → [confirm gate] → END

`thread_context`（選填）是輪與輪之間的上下文管理：整段對話上限與對話摘要，見
`dev.chat.thread_context`。沒給就沒有這段。

每個 flow 是一個 CompiledStateGraph（見 `dev.chat.flow_builders`），與主圖共用
`ChatState`。IntentRouter 只負責分類與路由，實際邏輯在 flow 內。

用法：
    router = IntentRouter(
        flows={
            "create_record": create_record_flow.build(),
            "chitchat":      chitchat_flow.build(),
            ...
        },
        default_flow="fallback",
        checkpointer=checkpointer,
        callbacks=[tracing_handler],      # 選填，原樣放進 graph config
    )
    reply = await router.chat(thread_id=..., message=..., tenant_id=..., ...)
    # 或串流：
    async for event in router.astream_events(thread_id=..., message=..., callbacks=[...]): ...
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.constants import TAG_NOSTREAM
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import StateSnapshot
from loguru import logger

from dev.chat.attachments import current_attachments
from dev.chat.client_tools import answered_tool_call_ids, client_tool_names
from dev.chat.confirm_gate import (
    CONFIRM_GATE_NODE,
    client_calls_of,
    confirm_card_payload,
    needs_confirm,
    pending_confirmations,
    read_decision,
)
from dev.chat.declare import (
    Checkpoint,
    collect_llm_reply_nodes,
    collect_text_reply_nodes,
    implements,
    text_reply_node,
)
from dev.chat import introspection
from dev.chat.form_escape import FormEscapeDetector
from dev.chat.intent_classifier import IntentClassifier
from dev.chat.open_exit import assert_open_exit_names_isolated
from dev.chat.state import ChatState
from dev.chat.thread_context import ThreadContext
from dev.chat.turn_interceptor import TurnInterceptor
from dev.contracts.graph import EdgeSpec, NodeSpec
from dev.contracts.inference import CallPolicy, InferencePriority, call_policy
from dev.contracts.llm import extract_text
from dev.contracts.node_io import mark_node, route_labels
from dev.contracts.run_config import RunContext, build_run_config

# SSE heartbeat 間隔。前端若設了「一段時間沒收到任何事件就中止」，依賴這個機制。
_PING_INTERVAL_SECONDS = 15


# 意圖分類信心門檻的**預設值**。真正生效的是 `IntentRouter.__init__` 的
# `confidence_threshold`：誤判的代價隨 agent 而不同，不該由通用機制替所有 agent 決定。
_DEFAULT_CONFIDENCE_THRESHOLD = 0.5

# 表單內（`active_flow` 有值）判定「要離開表單」的門檻預設值，刻意比正常路由嚴格。
# 誤判成本不對稱：把使用者正常回答表單（例如回一個人名）誤判成想離開，會把他硬踢出
# 正在填的表單；該離開時沒偵測到只是多問一輪。寧可漏判也不要誤判。
#
# 單看 top1 分數擋不住：表單填答（例如人名）的 top1 可以很高。實際擋住誤判的是跟
# 下面 margin 門檻的雙重確認，表單填答的 top1 與第二名通常非常接近。這組值是在一份
# 小型評估集上校準的，各 agent 應依自己的資料覆寫。
_DEFAULT_ESCAPE_CONFIDENCE_THRESHOLD = 0.78

# 離開判斷的第二個訊號：top1-top2 margin。margin 太小代表分類器自己也在猶豫，
# 這種情況不該直接採信「離開」。
_DEFAULT_ESCAPE_MARGIN_THRESHOLD = 0.10

# 表單外（正常路由）cascade 升級門檻：主分類器信心不夠或跟第二名分不清楚時，升級問
# 後備分類器，不直接採信不確定的結果。這組值在評估集上驗證過「不會誤擋正常語句」
# 與「能接住 margin 很小的誤判」，沒有做完整的參數搜尋。
_DEFAULT_FALLBACK_CONFIDENCE_THRESHOLD = 0.70
_DEFAULT_FALLBACK_MARGIN_THRESHOLD = 0.05

# 否定線索：policy 層的 fail-safe（不進分類器）。embedding 相似度對否定語法不可靠，
# 這不是門檻能救的問題，可靠解是繞過 embedding、直接送懂語法的 LLM 判斷。命中就
# 無條件升級，寧可多打幾次 LLM，也不要讓「不要繼續建立」被判成「要建立」。
#
# 共用層不內建任何語言的詞彙表：埋在原始碼裡的預設值沒有可見度。`negation_markers`
# 參數預設空 tuple（不供應就不生效），實際詞彙表由各 agent 的設定檔提供，跟 intent
# 例句放在同一個地方。


def _has_negation_cue(text: str, markers: tuple[str, ...] = ()) -> bool:
    return any(marker in text for marker in markers)


def _parse_tool_output(output) -> Any:
    """把 `on_tool_end` 事件的 `output`（ToolMessage 或裸字串）剖析成 dict。

    慣例上 tool 回傳 JSON 字串，形如 `{"items": [...]}` 或 `{"error": "..."}`。
    剖析失敗時回 `{"raw": str(output)}` 而不拋例外：這裡在串流中途，一個格式異常的
    tool 輸出不值得炸掉整條串流。"""
    try:
        payload_str = getattr(output, "content", None) or output  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
        if isinstance(payload_str, str):
            return json.loads(payload_str)
        return payload_str
    except (ValueError, TypeError):   # 不是合法 JSON：送退化 payload，不炸掉整條 stream
        logger.warning(f"[IntentRouter] tool 輸出不是 JSON，以 raw 送出：{str(output)[:200]!r}")
        return {"raw": str(output)}


def _summarize_tool_result(payload: Any) -> dict:
    """把 `_parse_tool_output` 的結果濃縮成前端要的執行摘要。

    前端要區分三態：「成功有結果／執行完但查無結果／執行錯誤」，只給 `status: done`
    會讓「查無結果」看起來像成功。判斷順序：先看 `error`；沒有 error 再看 `items`
    陣列，長度就是「查到幾筆」；兩者都沒有的視為單純成功，不硬塞 resultCount。"""
    if not isinstance(payload, dict):
        return {"success": True}
    if payload.get("error"):
        return {"success": False, "error": str(payload["error"])}
    if isinstance(payload.get("items"), list):
        return {"success": True, "resultCount": len(payload["items"])}
    return {"success": True}


def _has_client_tool_call(data: dict, client_names: set) -> bool:
    """這個 `on_chain_end` 的輸出裡有沒有用戶端工具呼叫。

    **這是 `elif` 鏈的守門條件，不是裝飾。** 只看 `client_names` 非空的話，每一個
    `on_chain_end` 都會被用戶端呼叫那一支接走，後面「樣板回覆要發 text」那一支
    永遠輪不到，症狀是確認卡片按取消後畫面上一個字都沒有。
    """
    output = data.get("output") or {}
    if not isinstance(output, dict):
        return False
    for msg in (output.get("messages") or []):
        if msg.__class__.__name__ != "AIMessage":
            continue
        for call in (getattr(msg, "tool_calls", None) or []):  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
            if name in client_names:
                return True
    return False


def _client_calls_sent_before(
    snapshot: StateSnapshot, client_names: set, without_confirm: Iterable[str] | None,
) -> set[str]:
    """這一輪開始之前已經送給用戶端的呼叫 id。

    主要來源是 state 的 `sent_client_tool_call_ids`（`_stream` 在一輪跑完時寫）。

    **暫停在 interrupt 的那一輪寫不進去**（見 `IntentRouter._record_sent_client_calls`），
    所以 checkpoint 停在暫停中時另外補：最後一則 AIMessage 裡免確認、或暫停前就已確認
    的用戶端呼叫，在暫停那一輪已經照發送規則送出了。確認閘門續跑時會把同一則
    AIMessage 原樣回傳，不補的話那些呼叫會再送一次。這裡用的是發送那一支的同一套
    判準（`needs_confirm` 與已確認 id），不是看位置猜。

    前提：flow 送出用戶端呼叫之後那一輪就結束（`react_loop` 是這樣）。若某個 flow 送出
    呼叫之後又在 flow 內部 interrupt，父層 messages 還沒有那則 AIMessage，推不回來，
    續跑時會重送。
    """
    values = snapshot.values or {}
    sent = set(values.get("sent_client_tool_call_ids") or [])
    if snapshot.next and client_names:
        confirmed = set(values.get("confirmed_client_tool_call_ids") or [])
        last_ai = next(
            (m for m in reversed(values.get("messages") or [])
             if m.__class__.__name__ == "AIMessage"),
            None,
        )
        if last_ai is not None:
            sent |= {
                c["id"] for c in client_calls_of(last_ai, client_names)
                if c["id"] and (not needs_confirm(c["name"], without_confirm) or c["id"] in confirmed)
            }
    return sent


def _leaf_interrupt_ids(state: StateSnapshot) -> list[str]:
    """`aget_state(subgraphs=True)` 的結果往下走到最深層，收沒有 error 的 task 的 interrupt id。

    task 的 `state` 是 `StateSnapshot` 代表它是子圖、往下走；`None` 或只是 config
    （沒要 subgraphs 時）就是葉節點。
    """
    ids: list[str] = []
    for task in state.tasks:
        if isinstance(task.state, StateSnapshot):
            ids.extend(_leaf_interrupt_ids(task.state))
        elif task.error is None:
            ids.extend(i.id for i in task.interrupts)
    return ids


def _task_chunk(chunk: Any) -> dict | None:
    """`tasks` 串流的一筆（`(namespace, "tasks", payload)`）→ `{"ns": [...], **payload}`。其他形狀回 None。"""
    if not (isinstance(chunk, tuple) and len(chunk) == 3 and chunk[1] == "tasks" and isinstance(chunk[2], dict)):
        return None
    return {"ns": [str(part) for part in chunk[0]], **chunk[2]}


def _is_inner_node_event(metadata: dict) -> bool:
    """這個 `on_chain_end` 事件是否來自 flow **內部**的節點（而非 flow 本身）。

    flow 以 subgraph 掛進 parent graph，一次執行會發出**兩個** `on_chain_end`：

        1. flow 內部那個真正的回覆節點結束（name = 節點名）
        2. flow 作為 parent graph 的節點結束（name = flow 在 `flows` 裡的鍵）

    兩者同名時（例如 flow 叫 echo、裡面唯一的節點也叫 echo），只比對名字會把同一段
    文字送兩次。不報錯、不掉東西，只是重複，最難發現的那種。

    判別依據是 `checkpoint_ns`：subgraph 內的節點帶非空的 namespace，flow 作為
    parent 節點的那次沒有這個鍵。不用 `(flow, node)` 配對（那要 `_stream` 知道 flow
    的拓撲），也不用 `parent_ids` 長度（更依賴實作細節）。

    這依賴 LangGraph 沒有承諾的 metadata 行為。哪天 parent 節點也帶 ns，這裡會靜默
    退回重複發送；`test_no_duplicate_text_when_flow_name_equals_node_name` 是哨兵。
    """
    return bool(metadata.get("checkpoint_ns"))


class IntentRouter:
    """Routing pattern：分類使用者意圖，路由到預先定義的 flow subgraph。"""

    def __init__(
        self,
        flows: dict[str, Any],
        default_flow: str,
        checkpointer: BaseCheckpointSaver,
        intent_classifier: IntentClassifier | None = None,
        fallback_classifier: IntentClassifier | None = None,
        confidence_threshold: float = _DEFAULT_CONFIDENCE_THRESHOLD,
        fallback_margin_threshold: float = _DEFAULT_FALLBACK_MARGIN_THRESHOLD,
        escape_confidence_threshold: float = _DEFAULT_ESCAPE_CONFIDENCE_THRESHOLD,
        escape_margin_threshold: float = _DEFAULT_ESCAPE_MARGIN_THRESHOLD,
        negation_markers: tuple[str, ...] = (),
        callbacks: Sequence[BaseCallbackHandler] = (),
        turn_interceptors: tuple[TurnInterceptor, ...] = (),
        escape_detector: FormEscapeDetector | None = None,
        entry_flow: str | None = None,
        client_tools_without_confirm: Iterable[str] | None = None,
        thread_context: ThreadContext | None = None,
        inference_priority: InferencePriority | str | None = None,
        turn_timeout_s: float | None = None,
    ):
        """`intent_classifier`：**主分類器**（例如 `EmbeddingIntentClassifier`）。只回答
        「這句話像哪個 intent、分數多少」；升不升級、要不要離開表單都不是它的事。
        `None` 表示不分類：一律走 `active_flow` 或 `default_flow`。

        `fallback_classifier`：cascade 的升級層（例如 `LLMIntentClassifier`）。`None`
        表示不啟用 cascade，主分類器的結果直接採信。給了才會在兩種情況升級：
        (1) 表單外，主分類器信心不夠或 top1-top2 margin 太小；(2) 訊息含否定線索
        （`negation_markers`），不管表單內外、不管信心多少都升級。

        `confidence_threshold`：低於此值的分類結果不採信，一律走 `default_flow`。這是
        agent 的領域策略，建議由組裝處顯式宣告。給了 `fallback_classifier` 時，它也是
        表單外升級的觸發點之一。

        `fallback_margin_threshold`：表單外，top1-top2 margin 低於此值也觸發升級。

        `escape_confidence_threshold`／`escape_margin_threshold`：表單內判定「這句話是
        要離開，不是在回答表單」需要**同時**滿足的信心與 margin。

        `negation_markers`：否定線索詞彙表，預設空 tuple（不供應就不生效）。

        `checkpointer`：**必填**，由組裝根注入。共用層不自取依賴，同一行程裡的不同
        agent 才能各用自己的 checkpointer。

        `callbacks`：追蹤用的 LangChain callback handlers，由呼叫端注入。每次執行時與
        單次請求帶的 `callbacks` 合併（建構時的在前），原樣放進 graph config。

        `turn_interceptors`：每輪開始前、不受 `active_flow` 影響的前置攔截器（見
        `dev.chat.turn_interceptor`）。依序呼叫，第一個回傳非 None 的獲勝。預設空 tuple，
        不供應就不影響行為（多一個無操作的節點）。

        `escape_detector`：表單內「要不要離開」的判斷策略（見 `dev.chat.form_escape`）。
        預設 None：表單內用主分類器的信心與 margin 判斷。注入時表單內不再每輪分類，
        只問偵測器；偵測器說離開但給不出去處時才分類一次，分類又判回目前的 flow 就送
        `default_flow`，偵測器的「離開」不被分類器推翻。

        `entry_flow`：agent 主動開場（沒有使用者訊息）時進哪個 flow。它與
        `default_flow` 是不同的問題：後者是「訊息無法辨識時的收容所」，前者是「根本
        沒有訊息時的起點」。對「沒有東西」做分類再落到預設值，是把兩種情況當成一種。

        `client_tools_without_confirm`：不需要確認的用戶端工具白名單。沒列的一律要先
        確認（見 `dev.chat.confirm_gate`）。

        `thread_context`：輪與輪之間的上下文管理（整段對話上限、對話摘要），掛在每一輪的最前面，
        見 `dev.chat.thread_context`。預設 None：不摘要、沒有整段上限。

        `inference_priority`／`turn_timeout_s`：整張圖（一輪）的推論優先序與時限，見
        `dev.contracts.inference`。每一輪開始時生效，節點與單次呼叫可以再宣告、內層優先；
        節點的時限不會超過這一輪剩下的時間。預設 None：不帶優先序 header、不限時。
        """
        if checkpointer is None:
            raise ValueError("checkpointer 不可為 None：由組裝根注入")
        if default_flow not in flows:
            raise ValueError(f"default_flow {default_flow!r} not in flows")
        if entry_flow is not None and entry_flow not in flows:
            raise ValueError(f"entry_flow {entry_flow!r} not in flows")
        self._entry_flow = entry_flow
        # 白名單，預設要確認：前端新增工具而忘了更新政策時，最糟是多問一次。
        self._client_tools_without_confirm = frozenset(client_tools_without_confirm or ())
        # 門檻設錯不會報錯，只會讓行為變怪（<0 等於門檻失效、>1 等於所有訊息都掉進
        # default_flow），症狀離原因很遠。建構期就擋掉。
        if not 0.0 <= confidence_threshold <= 1.0:
            raise ValueError(
                f"confidence_threshold 必須介於 0.0 與 1.0 之間（含），收到 {confidence_threshold!r}"
            )
        if not 0.0 <= escape_confidence_threshold <= 1.0:
            raise ValueError(
                f"escape_confidence_threshold 必須介於 0.0 與 1.0 之間（含），收到 {escape_confidence_threshold!r}"
            )
        if not 0.0 <= fallback_margin_threshold <= 1.0:
            raise ValueError(
                f"fallback_margin_threshold 必須介於 0.0 與 1.0 之間（含），收到 {fallback_margin_threshold!r}"
            )
        if not 0.0 <= escape_margin_threshold <= 1.0:
            raise ValueError(
                f"escape_margin_threshold 必須介於 0.0 與 1.0 之間（含），收到 {escape_margin_threshold!r}"
            )
        # 開放出口的節點與別的 flow 的回覆節點同名時，出口未經檢查的內容會被白名單放行
        assert_open_exit_names_isolated(flows)
        self._flows = flows
        self._default_flow = default_flow
        self._classifier = intent_classifier
        self._fallback_classifier = fallback_classifier
        self._checkpointer = checkpointer
        self._callbacks: tuple[BaseCallbackHandler, ...] = tuple(callbacks)
        self._confidence_threshold = confidence_threshold
        self._fallback_margin_threshold = fallback_margin_threshold
        self._escape_margin_threshold = escape_margin_threshold
        self._escape_confidence_threshold = escape_confidence_threshold
        self._negation_markers = negation_markers
        self._turn_interceptors = turn_interceptors
        self._escape_detector = escape_detector
        if thread_context is not None and not isinstance(thread_context, ThreadContext):
            raise TypeError(f"thread_context 要是 ThreadContext，收到 {type(thread_context).__name__}")
        self._thread_context = thread_context
        # 建構期就驗值，設錯不要等到第一輪才炸
        with call_policy(priority=inference_priority, timeout_s=turn_timeout_s):
            pass
        self._inference_priority = inference_priority
        self._turn_timeout_s = turn_timeout_s
        self._graph: CompiledStateGraph | None = None
        # `text_reply_nodes` 的 lazy 快取，None 代表還沒算過（見該 property）。
        self._text_reply_nodes_cache: frozenset[str] | None = None
        # 同上，`@llm_reply_node` 白名單的 lazy 快取。
        self._llm_reply_nodes_cache: frozenset[str] | None = None

    @property
    def flow_names(self) -> list[str]:
        """已註冊的 flow 名稱（供內省工具用）。"""
        return list(self._flows.keys())

    @property
    def default_flow(self) -> str:
        return self._default_flow

    @property
    def confidence_threshold(self) -> float:
        """實際生效的信心門檻（供內省工具用）。門檻是建構參數，原始碼裡的常數只是預設值。"""
        return self._confidence_threshold

    @property
    def escape_confidence_threshold(self) -> float:
        """實際生效的表單內離開門檻，理由同 `confidence_threshold`。"""
        return self._escape_confidence_threshold

    @property
    def fallback_margin_threshold(self) -> float:
        """表單外的 top1-top2 margin 門檻，低於此值升級到後備分類器。"""
        return self._fallback_margin_threshold

    @property
    def escape_margin_threshold(self) -> float:
        """表單內離開判斷的 margin 門檻。"""
        return self._escape_margin_threshold

    @property
    def has_llm_fallback(self) -> bool:
        """有沒有啟用 cascade（主分類器 + 後備）。讓內省工具不必讀私有欄位就能如實描述
        路由邏輯，而不是把兩層 cascade 壓縮成單一門檻。"""
        return self._fallback_classifier is not None

    @property
    def has_intent_classifier(self) -> bool:
        """有沒有注入主分類器。沒有就不分類，一律走 `active_flow` 或 `default_flow`。"""
        return self._classifier is not None

    @property
    def has_turn_interceptors(self) -> bool:
        """有沒有注入前置攔截器。沒有時 `intercept_turn` 節點照樣在圖上，但什麼都不攔。"""
        return bool(self._turn_interceptors)

    @property
    def has_callbacks(self) -> bool:
        """建構時有沒有注入追蹤 callbacks。只在每次請求帶入的看不到。"""
        return bool(self._callbacks)

    @property
    def text_reply_nodes(self) -> frozenset[str]:
        """各 flow 用 `@text_reply_node` 宣告的樣板回覆節點名（跨 flow 取聯集）。

        `_stream` 靠這組名字決定哪些 `on_chain_end` 要手動發文字。

        取值自足：不依賴 `_build()`，呼叫端不必先觸發任何東西。若靠「先呼叫一個看似
        無用的函式來觸發副作用」，重構時很容易被當成冗餘刪掉，樣板回覆就靜默消失。
        也不會順帶編譯整張圖：flow subgraph 在傳進來之前就已各自編譯好。
        """
        if self._text_reply_nodes_cache is None:
            names: set[str] = set()
            for subgraph in self._flows.values():
                # `recursive=True`：flow 可能把 subgraph 再掛成自己的節點，marker 在
                # 更內層。見 `_node_markers`。
                names |= collect_text_reply_nodes(subgraph, recursive=True)
            self._text_reply_nodes_cache = frozenset(names)
        return self._text_reply_nodes_cache

    @property
    def llm_reply_nodes(self) -> frozenset[str]:
        """帶 `@llm_reply_node` 宣告的節點名：**LLM token 可以外流的白名單**。

        與 `text_reply_nodes` 對稱，都由節點自己宣告，router 不維護名單。為什麼是
        白名單見 `declare/llm_reply.py`。
        """
        if self._llm_reply_nodes_cache is None:
            names: set[str] = set()
            for subgraph in self._flows.values():
                names |= collect_llm_reply_nodes(subgraph, recursive=True)
            self._llm_reply_nodes_cache = frozenset(names)
        return self._llm_reply_nodes_cache

    def get_flow_graph(self, name: str):
        """回傳指定 flow 的已編譯 subgraph（供內省工具畫出實際的節點與邊）。"""
        return self._flows[name]

    def graph_nodes(self) -> list[NodeSpec]:
        """整張圖（xray=1，含 flow 內部）的節點，翻成中立 `NodeSpec`（`GraphIntrospectable`）。

        是方法不是 property：背後會編譯整張圖，見 `dev.contracts.graph.GraphIntrospectable`。
        `interrupt()` 是執行期呼叫，從圖上看不出來，所以不標 `INTERRUPT`。
        """
        graph = self.get_compiled_graph().get_graph(xray=1)
        routing = {e.source for e in graph.edges if e.conditional}
        return introspection.graph_nodes(graph, set(), routing)

    def graph_edges(self) -> list[EdgeSpec]:
        """整張圖（xray=1）的邊，翻成中立 `EdgeSpec`（`GraphIntrospectable`）。"""
        return introspection.graph_edges(self.get_compiled_graph().get_graph(xray=1))

    def get_compiled_graph(self):
        """回傳整體已編譯的 `CompiledStateGraph`（lazy build，第一次取用時才編譯）。

        **是方法不是 property**，理由見 `declare/graph_introspection.py`：這個存取點
        背後藏著 lazy compile，而 Protocol 的 `isinstance` 探測會實際呼叫 property。"""
        return self._get_graph()

    def _build(self):
        classifier = self._classifier
        fallback_classifier = self._fallback_classifier
        default_flow = self._default_flow
        flow_names = list(self._flows.keys())
        escape_threshold = self._escape_confidence_threshold
        escape_margin_threshold = self._escape_margin_threshold
        fallback_threshold = self._confidence_threshold
        fallback_margin_threshold = self._fallback_margin_threshold
        turn_interceptors = self._turn_interceptors
        escape_detector = self._escape_detector

        @implements(Checkpoint.GUARDRAILS)
        async def intercept_turn_node(state: ChatState) -> dict:
            """每輪最先跑的節點，在 `classify_intent` 之前，不受 `active_flow` 影響。
            依序問每個攔截器，第一個回傳非 None 的獲勝。"""
            for interceptor in turn_interceptors:
                result = await interceptor.check(state)
                if result is not None:
                    logger.warning(
                        f"[IntentRouter:intercept] triggered by {interceptor.__class__.__name__}"
                    )
                    update: dict = {"intercepted_reply": result.reply}
                    if result.clear_active_flow:
                        update["active_flow"] = None
                    if result.state_update:
                        update.update(result.state_update)
                    return update
            return {"intercepted_reply": None}

        @route_labels({"intercepted": "這句被攔截（例：高風險訊息）", "not_intercepted": "沒有攔截"})
        def route_after_intercept(state: ChatState) -> str:
            return "intercepted" if state.get("intercepted_reply") else "not_intercepted"

        @text_reply_node
        async def intercept_reply_node(state: ChatState) -> dict:
            reply = state.get("intercepted_reply") or ""
            return {"messages": [AIMessage(content=reply)], "intercepted_reply": None}

        def _top1_and_margin(result) -> tuple[float, float]:
            """從 IntentResult 算 top1 分數與 top1-top2 margin。只有 embedding 分類器會
            填 `scores`；沒有時退化成只有一個分數，margin 視為與 top1 相同（沒有第二名
            可比，不算猶豫）。"""
            scores = result.scores
            if not scores:
                return result.confidence, result.confidence
            ordered = sorted(scores.values(), reverse=True)
            top1 = ordered[0]
            top2 = ordered[1] if len(ordered) > 1 else 0.0
            return top1, top1 - top2

        @implements(Checkpoint.INTENT_RECOGNITION, Checkpoint.CONFIDENCE_SCORE)
        async def classify_intent_node(state: ChatState):
            """Cascade 與表單內離開判斷的 policy（分類器本身不懂表單，見
            `dev.chat.intent_classifier`）。

            決策順序：
            1. 訊息含否定線索 → 跳過主分類器，直接問 `fallback_classifier`（若有）。
            2. **表單內**（`active_flow` 有值）：
               - 分類回自己 → 維持 sticky
               - 分類到別的，且信心與 margin **都**達到離開門檻 → 離開（清 `active_flow`）
               - 否則 → 維持 sticky，**不呼叫 fallback**：表單內的不確定一律傾向當成
                 填答，避免每一句填答都誤觸 LLM。
            3. **表單外**：主分類器信心不足或 margin 太小 → 升級 `fallback_classifier`；
               否則直接採信。
            """
            active_flow = state.get("active_flow")
            # agent 主動開場：這一輪**沒有使用者輸入**，沒有東西可分類。不早退的話會去
            # 分類 checkpointer 還原的**上一句**，讓 flow 把上一句再處理一次（例如重複
            # 寫入一筆紀錄），而使用者什麼都沒做。
            if state.get("agent_initiated"):
                logger.info("[IntentRouter:classify] 跳過：agent 主動開場，沒有新輸入")
                return {"intent": (self._entry_flow or active_flow or default_flow),
                        "confidence": 1.0}
            if classifier is None:
                return {"intent": (active_flow or default_flow), "confidence": 1.0}
            last_human = next(
                (m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None
            )
            if last_human is None:
                return {"intent": (active_flow or default_flow), "confidence": 1.0 if active_flow else 0.0}
            # content 型別上可能是 list（多段內容）；extract_text 對字串不改行為
            text = extract_text(last_human.content)
            if not text:
                # 只傳檔、沒打字：沒有文字可分類，不拿空字串去呼叫模型
                return {"intent": (active_flow or default_flow), "confidence": 1.0}
            negation = _has_negation_cue(text, self._negation_markers)

            # ── 表單內，注入了偵測器 ────────────────────────────────────────
            if active_flow and active_flow in self._flows and escape_detector is not None:
                human_idx = max(i for i, m in enumerate(state["messages"]) if m is last_human)
                last_prompt = next(
                    (extract_text(m.content) for m in reversed(state["messages"][:human_idx])
                     if isinstance(m, AIMessage)), None,
                )
                decision = await escape_detector.detect(
                    text, active_flow=active_flow, last_prompt=last_prompt,
                )
                if not decision.leave:
                    logger.info(
                        f"[IntentRouter:classify] active_flow={active_flow!r} sticky "
                        f"| escape_detector source={decision.source}"
                    )
                    return {"intent": active_flow, "confidence": 1.0}
                target = decision.target_intent
                if target is None:
                    target = (await classifier.classify(text)).name
                    if target == active_flow:
                        # 偵測器判離開、分類器判回自己：不推翻偵測器，送 default_flow
                        logger.warning(
                            f"[IntentRouter:classify] active_flow={active_flow!r} escape "
                            f"(source={decision.source}) 但分類回自己 → {default_flow}"
                        )
                        target = default_flow
                logger.info(
                    f"[IntentRouter:classify] active_flow={active_flow!r} escaped → {target} "
                    f"| escape_detector source={decision.source}"
                )
                return {"intent": target, "confidence": 1.0, "active_flow": None}

            # ── 表單內，用分類器的分數判斷 ──────────────────────────────────
            if active_flow and active_flow in self._flows:
                if negation and fallback_classifier is not None:
                    llm_result = await fallback_classifier.classify(text)
                    logger.info(
                        f"[IntentRouter:classify] active_flow={active_flow!r} negation cue → "
                        f"forced fallback | {llm_result.name} ({llm_result.confidence:.2f})"
                    )
                    if llm_result.name != active_flow:
                        return {"intent": llm_result.name, "confidence": llm_result.confidence, "active_flow": None}
                    return {"intent": active_flow, "confidence": 1.0}

                result = await classifier.classify(text)
                top1, margin = _top1_and_margin(result)
                if result.name != active_flow and top1 >= escape_threshold and margin >= escape_margin_threshold:
                    logger.info(
                        f"[IntentRouter:classify] active_flow={active_flow!r} escaped → "
                        f"{result.name} (top1={top1:.2f}>={escape_threshold:.2f} margin={margin:.2f}>={escape_margin_threshold:.2f})"
                    )
                    return {"intent": result.name, "confidence": top1, "active_flow": None}
                # sticky 有兩種原因，log 分開講：「分類回自己」與「信心或 margin 不夠」
                # 混在同一句會在前者印出邏輯不成立的比較。
                if result.name == active_flow:
                    logger.info(
                        f"[IntentRouter:classify] active_flow={active_flow!r} sticky "
                        f"| reclassified as itself (top1={top1:.2f})"
                    )
                else:
                    logger.info(
                        f"[IntentRouter:classify] active_flow={active_flow!r} sticky "
                        f"| would-be={result.name} (top1={top1:.2f} margin={margin:.2f}, below escape threshold) "
                        f"| not escalating to fallback（避免表單填答誤觸 LLM）"
                    )
                return {"intent": active_flow, "confidence": 1.0}

            # ── 表單外（正常路由，cascade）────────────────────────────────
            if negation and fallback_classifier is not None:
                result = await fallback_classifier.classify(text)
                logger.info(f"[IntentRouter:classify] negation cue → forced fallback | {result.name} ({result.confidence:.2f})")
                return {"intent": result.name, "confidence": result.confidence}

            result = await classifier.classify(text)
            top1, margin = _top1_and_margin(result)
            if fallback_classifier is not None and (top1 < fallback_threshold or margin < fallback_margin_threshold):
                fb = await fallback_classifier.classify(text)
                logger.info(
                    f"[IntentRouter:classify] low confidence/margin (top1={top1:.2f} margin={margin:.2f}) "
                    f"→ escalate fallback | {fb.name} ({fb.confidence:.2f})"
                )
                return {"intent": fb.name, "confidence": fb.confidence}

            logger.info(f"[IntentRouter:classify] {result.name} (top1={top1:.2f} margin={margin:.2f})")
            return {"intent": result.name, "confidence": top1}

        threshold = self._confidence_threshold

        def route(state: ChatState) -> str:
            """分類結果 → flow name，並記錄「為什麼落到這個 flow」。

            `default_flow` 可能同時是一個正常 intent，又是低信心與未知 intent 的收容所。
            三種來源路由行為相同，但一律記下 `reason=`，讓 log 分得出來：
              - classified     ：分類結果就是這個 flow，信心足夠
              - low_confidence ：信心低於門檻，不採信
              - unknown_intent ：分類器給了 flows 裡不存在的名字（設定與 flow 註冊分岔）
              - agent_initiated：沒有使用者訊息，走 `entry_flow`
            """
            # 沒有使用者訊息 → agent 主動開場，不做分類。分類器對「沒有東西」只能給低
            # 信心，會落到 default_flow，而那不是這一輪的目的。
            if self._entry_flow and state.get("agent_initiated"):
                logger.info(
                    f"[IntentRouter:route] → {self._entry_flow} | reason=agent_initiated "
                    "| 沒有使用者訊息，走入口 flow 而非分類"
                )
                return self._entry_flow

            intent = state.get("intent") or default_flow
            confidence = state.get("confidence", 0.0)
            known = intent in self._flows

            # 不必檢查 `default_flow in self._flows`：`__init__` 已經檢查過。
            if confidence < threshold:
                logger.warning(
                    f"[IntentRouter:route] → {default_flow} | reason=low_confidence "
                    f"| intent={intent!r} confidence={confidence:.2f} threshold={threshold:.2f}"
                )
                return default_flow
            if not known:
                logger.warning(
                    f"[IntentRouter:route] → {default_flow} | reason=unknown_intent "
                    f"| intent={intent!r} confidence={confidence:.2f} "
                    f"| known_flows={flow_names}"
                )
                return default_flow
            logger.info(
                f"[IntentRouter:route] → {intent} | reason=classified "
                f"| confidence={confidence:.2f}"
            )
            return intent

        # 流程圖上的短標籤（與 `@node_io(label=…)` 同一個屬性）。這些框架節點沒有
        # `@node_io`，產生器推導不出「把對話送給 LLM」，所以 personal_data 在這裡宣告。
        mark_node(intercept_turn_node, label="攔截檢查", phase="入口",
                  personal_data="把使用者這句話送給注入的攔截策略（可能呼叫 LLM）")
        mark_node(intercept_reply_node, label="攔截回覆", phase="入口")
        mark_node(classify_intent_node, label="判斷意圖", phase="入口",
                  personal_data="把使用者這句話送給意圖分類的 LLM")

        # ── 寫入類用戶端工具的確認閘門 ──────────────────────────────────
        #
        # 放在 **router 層**（flow 之後）而不是 flow 內部：
        #   1. 政策只有一份：發送層的檢查與這個節點讀同一個 `without_confirm`。
        #   2. interrupt 當下頂層 state 就看得到那些 tool_calls；放在 flow 裡要往下
        #      鑽一層才讀得到，頂層讀到的是空的 messages 而不是錯誤。
        #
        # 這個節點只負責出卡片與記錄確認，壓住事件是發送層的事（見 `dev.chat.confirm_gate`）。
        without_confirm = self._client_tools_without_confirm

        # `@text_reply_node`：沒有 LLM token stream，但取消時那句話要發給使用者。
        # 它是 parent 層節點，會被 `parent_text_reply_nodes` 收到，不走 flow 層那條。
        @text_reply_node
        async def confirm_client_tool_calls_node(state: ChatState):
            from langgraph.types import interrupt

            client_names = {
                t["name"] for t in (state.get("client_tools") or [])
                if isinstance(t, dict) and isinstance(t.get("name"), str)   # 沒有名字的宣告配不到任何工具呼叫
            }
            already = state.get("confirmed_client_tool_call_ids") or []
            calls = pending_confirmations(
                state.get("messages") or [], client_names, without_confirm,
                already_confirmed=already,
            )
            if not calls:
                # 路由說要確認而這裡算出沒有東西要確認 → 兩邊判準分岔了。不靜默通過：
                # 靜默通過的後果是寫入在沒有卡片的情況下發生。
                raise RuntimeError(
                    "防呆：路由到確認閘門但沒有待確認的呼叫——"
                    "`route_after_flow` 與 `pending_confirmations` 的判準分岔了"
                )

            titles = {}
            for item in (state.get("client_context") or []):
                if isinstance(item, dict) and item.get("description") == "fieldTitles":
                    value = item.get("value")
                    if isinstance(value, dict):
                        titles = value

            decision = interrupt(confirm_card_payload(calls, field_titles=titles))

            if not read_decision(decision):
                # 取消：不記任何 id，發送層繼續壓著那些呼叫。回一句話而不是靜默結束。
                from langchain_core.messages import AIMessage
                return {"messages": [AIMessage(content="好，这次不改。")]}

            # 確認：記下 id，並把**同一則** AIMessage 原樣回傳。`add_messages` 以 id
            # 取代，state 不會多一則；發送層要在某個 `on_chain_end` 的 output 裡看到
            # 那個呼叫才發得出去，只回 id 的話確認之後什麼都不會發生。
            last_ai = None
            for msg in reversed(state.get("messages") or []):
                if msg.__class__.__name__ == "AIMessage":
                    last_ai = msg
                    break
            return {
                "confirmed_client_tool_call_ids": list(already) + [c["id"] for c in calls],
                "messages": [last_ai] if last_ai is not None else [],
            }

        mark_node(confirm_client_tool_calls_node, label="確認寫入動作", phase="入口",
                  personal_data="把要改哪一格、改成什麼做成卡片給使用者確認（不送給任何 LLM）")

        def route_after_flow(state: ChatState):
            """flow 跑完之後：有待確認的寫入 → 閘門；否則結束。"""
            client_names = {
                t["name"] for t in (state.get("client_tools") or [])
                if isinstance(t, dict) and isinstance(t.get("name"), str)   # 沒有名字的宣告配不到任何工具呼叫
            }
            if not client_names:
                return END
            calls = pending_confirmations(
                state.get("messages") or [], client_names, without_confirm,
                already_confirmed=state.get("confirmed_client_tool_call_ids") or [],
            )
            return CONFIRM_GATE_NODE if calls else END

        builder = StateGraph(ChatState)
        builder.add_node("intercept_turn", intercept_turn_node)
        builder.add_node("intercept_reply", intercept_reply_node)
        builder.add_node("classify_intent", classify_intent_node)
        builder.add_node(CONFIRM_GATE_NODE, confirm_client_tool_calls_node)
        builder.add_edge(CONFIRM_GATE_NODE, END)
        for name, subgraph in self._flows.items():
            builder.add_node(name, subgraph)
            builder.add_conditional_edges(
                name, route_after_flow,
                {CONFIRM_GATE_NODE: CONFIRM_GATE_NODE, END: END},
            )

        entry = (
            self._thread_context.add_to(builder, then="intercept_turn")
            if self._thread_context is not None else "intercept_turn"
        )
        builder.add_edge(START, entry)
        builder.add_conditional_edges(
            "intercept_turn",
            route_after_intercept,
            {"intercepted": "intercept_reply", "not_intercepted": "classify_intent"},
        )
        builder.add_edge("intercept_reply", END)
        builder.add_conditional_edges(
            "classify_intent",
            route,
            {name: name for name in flow_names},
        )

        self._graph = builder.compile(checkpointer=self._checkpointer)
        logger.info(
            f"[IntentRouter] compiled | flows={flow_names} | default={default_flow} "
            f"| threshold={self._confidence_threshold:.2f} "
            f"| text_reply_nodes={sorted(self.text_reply_nodes)}"
        )

    def _get_graph(self) -> CompiledStateGraph:
        if self._graph is None:
            self._build()
        if self._graph is None:   # _build() 一定會設好；沒設好是 _build 本身的 bug，不是可恢復的狀態
            raise RuntimeError("IntentRouter._build() 沒有建出圖")
        return self._graph

    @implements(Checkpoint.OBSERVABILITY)
    def _build_config(
        self,
        *,
        thread_id: str,
        tenant_id: str | None = None,
        user_id: str | None = None,
        user_token: str | None = None,
        app_name: str | None = None,
        binding_ref: str | None = None,
        callbacks: Sequence[BaseCallbackHandler] = (),
    ) -> RunnableConfig:
        """組 LangGraph config：thread_id、tool 執行需要的身分 context、追蹤 callbacks。

        callbacks 是建構時注入的加上這次請求帶的，**建構時的在前**，原樣放進 config。
        實作在 `dev.contracts.run_config.build_run_config`，對話與批次共用同一份。
        """
        return build_run_config(
            RunContext(
                thread_id=thread_id,
                tenant_id=tenant_id,
                user_id=user_id,
                user_token=user_token,
                app_name=app_name,
                binding_ref=binding_ref,
            ),
            callbacks=(*self._callbacks, *callbacks),
        )

    def _turn_policy(self) -> AbstractContextManager[CallPolicy]:
        """這一輪的推論優先序與時限；時限從這一輪開始算。"""
        return call_policy(priority=self._inference_priority, timeout_s=self._turn_timeout_s)

    # ── 非串流版 ─────────────────────────────────────────────────────
    async def chat(
        self,
        thread_id: str,
        message: str,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        user_token: str | None = None,
        app_name: str | None = None,
        binding_ref: str | None = None,
        callbacks: Sequence[BaseCallbackHandler] = (),
    ) -> str:
        config = self._build_config(
            thread_id=thread_id, tenant_id=tenant_id, user_id=user_id,
            user_token=user_token, app_name=app_name,
            binding_ref=binding_ref, callbacks=callbacks,
        )
        # `message` 必填，所以這條路永遠不是 agent 主動開場。顯式寫出來而不是靠預設：
        # state 由 checkpointer 帶著走，不寫的話會沿用上一輪的值。
        stream_input: dict = {
            "messages": [HumanMessage(content=message)], "thread_id": thread_id,
            "agent_initiated": False,
        }
        if user_id:
            stream_input["user_id"] = user_id
        if tenant_id:
            stream_input["tenant_id"] = tenant_id
        # LangGraph 接受部分 state 當輸入，但型別宣告要求完整的 ChatState
        with self._turn_policy():
            result = await self._get_graph().ainvoke(stream_input, config=config)  # type: ignore[arg-type]
        last_msg = result["messages"][-1]
        # `.content` 不保證是字串，用 `extract_text` 統一還原成純字串。
        reply = extract_text(last_msg.content) if hasattr(last_msg, "content") else str(last_msg)
        logger.info(
            f"[IntentRouter] replied | thread={thread_id} | intent={result.get('intent','-')} "
            f"| len={len(reply)}"
        )
        return reply

    # ── 串流版 ───────────────────────────────────────────────────────
    #: 執行核心看這個決定要不要帶 `stream_steps=True`：沒有這個屬性的 agent 不支援那個參數
    streams_steps = True

    async def astream_events(
        self,
        thread_id: str,
        message: str | None = None,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        user_token: str | None = None,
        app_name: str | None = None,
        binding_ref: str | None = None,
        client_context: list | None = None,
        client_tools: list | None = None,
        tool_results: list | None = None,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
        callbacks: Sequence[BaseCallbackHandler] = (),
        stream_steps: bool = False,
    ) -> AsyncIterator[dict]:
        """跑 graph 並產生 SSE 事件（dict，可直接交給 sse-starlette）。

        yield 的 dict 形如 `{"event": "text"|"tool"|"ui"|"client_tool_call"|"interrupt"|
        "ping"|"done"|"error", "data": "<JSON 字串>"}`。

        `message` 可以是 None：由 agent 先開口的對話走這條，使用者不必為了讓對話開始
        而先打一句話。空訊息**不塞 HumanMessage**（塞 content="" 的會讓下游看到一則
        使用者沒說過的空發言）。

        `is_disconnected`：端點傳入的斷線檢查，用來提前收尾。
        `callbacks`：這次請求的追蹤 callbacks，接在建構時注入的之後。
        """
        config = self._build_config(
            thread_id=thread_id, tenant_id=tenant_id, user_id=user_id,
            user_token=user_token, app_name=app_name,
            binding_ref=binding_ref, callbacks=callbacks,
        )
        # 沒有新訊息、而且這個 thread 已經暫停在某個 interrupt：**不要跑圖**，把停在
        # 那裡的 interrupt 原樣再送一次。前端重新進入對話頁時常會自動 `run({})`；
        # 從 START 重跑會讓 flow 把上一句再處理一次（例如重複寫入），而使用者什麼都
        # 沒做。重新進入暫停中的對話該看到的是「你停在哪」，這條路徑沒有任何副作用。
        #
        # 只在 `message is None` 時檢查：帶新訊息進來是真的要往下走，交給圖處理。
        if message is None:
            pending = await self._check_interrupted(config)
            if pending is not None:
                logger.info(
                    f"[IntentRouter] 已暫停於 interrupt，重送而不重跑 | thread={thread_id}"
                )
                yield {
                    "event": "interrupt",
                    "data": json.dumps(pending, ensure_ascii=False),
                }
                return

        # 只傳檔、沒打字也是使用者送出的一輪，不是 agent 主動開場（那會跳過分類、重跑開場白）
        has_input = bool(message) or (message is not None and bool(current_attachments()))
        messages = [HumanMessage(content=message or "")] if has_input else []
        # user_id／thread_id／tenant_id 除了進 configurable 也放進初始 state：節點函式
        # 只收得到 state（見 `ChatState`）。resume 不必重做，checkpointer 會帶著走。
        # `agent_initiated` 由入口層明說，不讓 router 從 messages 推。
        stream_input: dict = {
            "messages": messages,
            "thread_id": thread_id,
            "agent_initiated": not messages,
        }
        if user_id:
            stream_input["user_id"] = user_id
        if tenant_id:
            stream_input["tenant_id"] = tenant_id
        if client_context:
            # 進 state 不進 config：節點函式讀不到 config
            stream_input["client_context"] = client_context
        if client_tools:
            stream_input["client_tools"] = client_tools
        if tool_results:
            # **先去重再注入。** 用戶端每一輪送上來的是累積的工具結果，而 checkpointer
            # 已經有歷史；重複注入會讓 provider 回 400，且錯的歷史進了 checkpoint 之後
            # 整條 thread 永久壞掉。見 `dev.chat.client_tools.answered_tool_call_ids`。
            answered = answered_tool_call_ids(
                ((await self._get_graph().aget_state(config)).values or {}).get("messages")
            )
            deduped = [r for r in tool_results
                       if r.get("tool_call_id") not in answered]
            dropped = len(tool_results) - len(deduped)
            if dropped:
                logger.info(
                    f"[IntentRouter] 丟棄 {dropped} 筆已經有結果的工具結果 "
                    f"| thread={thread_id} | 保留={len(deduped)}"
                )
            if not deduped:
                # 全部重複：仍然讓圖跑，歷史是完整的，模型接著說話即可。在這裡 return
                # 會讓用戶端等一個永遠不來的回應。
                logger.warning(
                    f"[IntentRouter] 這一輪的工具結果全部是重複的 | thread={thread_id}"
                )
            tool_results = deduped

        if tool_results:
            # 結果變成 `ToolMessage` 接在訊息列後面，`add_messages` 併進歷史。agent 節點
            # 看到的形狀與伺服器側 `ToolNode` 跑完的**完全一樣**，LLM 不需要知道是誰
            # 執行的。`tool_call_id` 必須對得上那則 AIMessage 的呼叫 id，否則多數
            # provider 會拒絕整個請求。
            stream_input["messages"] = list(stream_input["messages"]) + [
                ToolMessage(content=r["content"], tool_call_id=r["tool_call_id"])
                for r in tool_results
            ]
        async for ev in self._stream(stream_input, config, thread_id, is_disconnected, stream_steps):
            yield ev

    async def aresume_events(
        self,
        thread_id: str,
        decision: object,   # resume 的值是用戶端送來的 JSON，原樣交給 Command(resume=)
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        user_token: str | None = None,
        app_name: str | None = None,
        binding_ref: str | None = None,
        # 這兩個與 `astream_events` **必須同時存在**：接入端通常用同一包 kwargs 呼叫
        # 兩支，少一個就是 resume 時 TypeError。續跑之後的工具呼叫同樣要知道用戶端
        # 宣告了什麼，行為要與 `astream_events` 一致。
        client_context: list | None = None,
        client_tools: list | None = None,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
        callbacks: Sequence[BaseCallbackHandler] = (),
        stream_steps: bool = False,
    ) -> AsyncIterator[dict]:
        """恢復被 `interrupt()` 暫停的圖。

        `decision` 直接對應 `Command(resume=decision)`，`interrupt()` 呼叫處會原樣拿回
        這個值，形狀由那個節點自己決定（wire format 慣例是 camelCase）。這一層不解讀
        `decision`，送出的 interrupt payload 也原樣轉發；payload 的自我描述外殼
        （`{"type", "payload"}`）由節點自己包。

        必須用暫停當下的同一個 `thread_id`：它就是 checkpointer 的載入指標，不另設
        resume token。
        """
        from langgraph.types import Command

        config = self._build_config(
            thread_id=thread_id, tenant_id=tenant_id, user_id=user_id,
            user_token=user_token, app_name=app_name,
            binding_ref=binding_ref, callbacks=callbacks,
        )
        # 與 `astream_events` 一樣進 state 不進 config。`Command(update=...)` 是續跑時
        # 唯一能把 state 補進去的途徑。
        update: dict = {}
        if client_context:
            update["client_context"] = client_context
        if client_tools:
            update["client_tools"] = client_tools

        stream_input: Command[Any] = (
            Command(resume=decision, update=update) if update else Command(resume=decision)
        )
        async for ev in self._stream(stream_input, config, thread_id, is_disconnected, stream_steps):
            yield ev

    async def pending_interrupts(self, thread_id: str) -> list[str]:
        """這段對話正在等回答的 interrupt id（LangGraph 的 `Interrupt.id`）。沒有就回空清單。

        AG-UI 端點續跑前用它比對客戶端回的 interruptId。只讀 checkpoint，不跑圖。

        **從子圖最深層的 task 收，不看父圖那層。** flow 以子圖掛在父圖上，父圖的 task
        要等整個子圖跑完才結束，期間父圖一直列著「進子圖時撞到的那個 interrupt」。
        確認節點已經跑完、子圖停在下一個節點（例如寫入中途斷線）時，父圖仍說卡片在等，
        重送同一個 id 就會再跑一次寫入。最深層的 task 才反映子圖實際停在哪裡。

        **帶 error 的 task 不算。** 續跑之後節點丟例外，checkpoint 照樣留著那個
        interrupt；再送一次 resume 時 LangGraph 會把**上一次**的回答再交給節點，
        於是寫入又跑一次。卡片已經回答過，就不再收。
        """
        config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        state = await self._get_graph().aget_state(config, subgraphs=True)
        return _leaf_interrupt_ids(state)

    async def _check_interrupted(self, config: RunnableConfig) -> Any | None:
        """判斷 graph 是暫停在 `interrupt()`，還是真的跑完。

        v2 `astream_events` 兩種情況的事件流長得一樣，所以事後用穩定的 `aget_state`
        判斷：`state.next` 非空代表暫停中，`state.tasks` 只用來取 interrupt payload。
        任一時刻預期只有一個 interrupt；出現多個 task 或多個 interrupt 是設計外的
        情況，直接 raise，不猜第一個當答案。"""
        state = await self._get_graph().aget_state(config)
        if not state.next:
            return None
        if len(state.tasks) != 1:
            raise RuntimeError(
                f"防呆：graph 暫停但 state.tasks 有 {len(state.tasks)} 個，預期恰好 1 個（thread={config})"
            )
        task = state.tasks[0]
        if len(task.interrupts) != 1:
            raise RuntimeError(
                f"防呆：暫停節點 {task.name} 有 {len(task.interrupts)} 個 interrupt，預期恰好 1 個"
            )
        return task.interrupts[0].value

    async def _record_sent_client_calls(
        self, config: RunnableConfig, start_values: dict, sent: list[str],
    ) -> None:
        """把送出過的用戶端工具呼叫 id 併進 state 的送出紀錄。只在圖跑完時呼叫；沒有新的就不寫。

        `sent` 除了這一輪送出的，還包含從暫停中的 checkpoint 推回來的那些：它們也要
        寫進紀錄，否則下一輪 checkpoint 不再是暫停狀態，就推不回來了。

        **暫停在 interrupt 時不能寫**：`aupdate_state` 會產生新的 checkpoint，暫停中那個
        task 的 interrupt 跟著消失，`pending_interrupts` 收不到 id、續跑對不上卡片。
        暫停那一輪送出的呼叫改由 `_client_calls_sent_before` 從 checkpoint 推回來。

        `as_node` 指定確認閘門：它只有一條固定邊到 END，寫完之後 `next` 一定是空的。
        不指定的話 LangGraph 取最後寫入的節點，若是 flow，會重算 `route_after_flow`。
        """
        before = list(start_values.get("sent_client_tool_call_ids") or [])
        added = [cid for cid in dict.fromkeys(sent) if cid not in set(before)]
        if not added:
            return
        merged = before + added
        # 先讀再整份覆寫：同一個 thread 兩條 stream 並行時會互蓋，並行本來就不支援。
        # 寫失敗不讓整輪變成 error：內容都送完了，漏記的後果是之後可能重送，
        # 而有結果的呼叫還有 `answered` 擋著。
        try:
            await self._get_graph().aupdate_state(
                config, {"sent_client_tool_call_ids": merged}, as_node=CONFIRM_GATE_NODE,
            )
        except Exception:  # noqa: BLE001 — 輔助紀錄，寫不進去只記日誌
            logger.exception(f"[IntentRouter] 送出紀錄寫入失敗 | ids={added}")

    async def _stream(
        self,
        stream_input: Any,
        config: RunnableConfig,
        thread_id: str,
        is_disconnected: Callable[[], Awaitable[bool]] | None,
        stream_steps: bool = False,
    ) -> AsyncIterator[dict]:
        """`astream_events`／`aresume_events` 共用的 producer/consumer SSE 迴圈。兩者
        唯一的差異是 `stream_input`（新訊息或 `Command(resume=...)`）。

        `stream_steps`：執行核心（`dev.chat.core`）要每一步的開始與結果時帶 True。圖改用
        LangGraph 的 `tasks` 串流（含子圖）跑，每個 task 事件原樣送成 `{"event": "step",
        "data": {"ns": [...], **task}}`；`data` 是 dict 不是 JSON 字串（裡面有訊息物件與例外，
        由核心決定怎麼送）。不帶就跟以前一樣，不送 `step`。"""
        # 樣板回覆節點名（沒有 LLM token stream，要在 on_chain_end 手動發 text），由各
        # flow 的節點自己宣告。flow 以 subgraph 掛進 parent graph，同名時會命中兩次，
        # 下方另外用 `_is_inner_node_event()` 濾掉「flow 作為 parent 節點」的那一次。
        text_reply_nodes = self.text_reply_nodes
        # LLM token 的外流白名單，同樣由節點宣告。
        llm_reply_nodes = self.llm_reply_nodes | collect_llm_reply_nodes(self._get_graph())

        # 上面那份只掃 flow subgraph。`intercept_reply`、確認閘門是直接掛在 parent
        # graph 上的節點，要另外收；它們天生沒有 checkpoint_ns，不能套
        # `_is_inner_node_event()` 那條過濾。
        parent_text_reply_nodes = collect_text_reply_nodes(self._get_graph())

        # 用戶端工具的名字，用來分辨「這個 tool_call 該送給用戶端」。
        #
        # 新的一輪從 `stream_input` 取（用戶端這次送上來的宣告）。**resume 那條路要從
        # checkpoint 取**：使用者在確認卡片按確認之後，被壓住的呼叫正是在 resume 這一輪
        # 才發出去。空集合不會報錯，只會讓發送分支整個被跳過：按了確認、畫面上什麼都
        # 沒發生。從 checkpoint 取也比較對：該用的是那個呼叫產生當時宣告的工具。
        start_snapshot = await self._get_graph().aget_state(config)
        start_values = start_snapshot.values or {}
        if isinstance(stream_input, dict):
            client_names = client_tool_names(stream_input.get("client_tools"))
        else:
            client_names = client_tool_names(start_values.get("client_tools"))
        # 已經送出的用戶端工具呼叫 id：**一個呼叫在一段對話裡只能送一次**。
        #
        # 同一輪內：`on_chain_end` 每一層都會發一次，巢狀 subgraph 的同一批 messages 會在
        # 內層節點、subgraph、flow、父圖各觸發一次，每次的 output 都有那則帶 tool_calls 的
        # AIMessage。不去重的話同一個 `toolCallId` 的 TOOL_CALL_START/ARGS/END 會重複
        # 好幾次。用 id 去重而不是猜哪一層才算「真的」：不管發幾次，一個呼叫就是一個。
        #
        # 跨輪：flow 的輸出帶著整段對話的 messages，上一輪送過的呼叫這一輪又會出現。
        # 所以從 state 的送出紀錄開始，見 `_client_calls_sent_before`。
        sent_before = _client_calls_sent_before(
            start_snapshot, client_names, self._client_tools_without_confirm,
        )
        sent_client_calls: set[str] = set(sent_before)
        # 這一輪新送出的 id，一輪結束時併進 state 的送出紀錄
        newly_sent: list[str] = []
        text_emitted = False

        # Heartbeat：graph 放進獨立的 producer task，把事件塞進 queue；消費端用
        # `wait_for(queue.get(), timeout)`，逾時就送 ping。不能直接對
        # `astream_events(...).__anext__()` 包 wait_for：逾時會 cancel 那個 coroutine，
        # 而它可能卡在 LLM 或 HTTP 呼叫中途，等於腰斬 graph。queue 讓逾時只取消
        # 「等 queue」這個 await，不影響 graph 的進度。
        _DONE = object()
        queue: asyncio.Queue[Any] = asyncio.Queue()

        async def _produce() -> None:
            try:
                # `stream_mode`／`subgraphs` 經 astream_events 轉給圖的 astream：輸出變成根圖的
                # `on_chain_stream`，其他事件（模型 token、工具、節點結束）不受影響
                step_kwargs: dict[str, Any] = {"stream_mode": ["tasks"], "subgraphs": True} if stream_steps else {}
                with self._turn_policy():
                    async for ev in self._get_graph().astream_events(
                        stream_input, config=config, version="v2",  # type: ignore[arg-type]  # 部分 state 當輸入，LangGraph 接受但型別宣告要求完整 ChatState
                        **step_kwargs,
                    ):
                        await queue.put(ev)
            except Exception as exc:  # noqa: BLE001 — 轉交給消費端統一處理錯誤
                await queue.put(exc)
            finally:
                await queue.put(_DONE)

        producer = asyncio.create_task(_produce())

        try:
            while True:
                if is_disconnected is not None and await is_disconnected():
                    # 這裡**刻意**腰斬 graph：使用者已經走了，繼續跑完只是白燒 LLM 額度。
                    # 前提是有副作用的節點有冪等保護（例如寫入請求帶 Idempotency-Key）：
                    # 斷線可能發生在寫入完成、checkpoint 還沒記錄的當下，使用者重送同一輪
                    # 會再跑一次那個節點。
                    logger.info(f"[IntentRouter:stream] client disconnected | thread={thread_id}")
                    producer.cancel()
                    break

                try:
                    item = await asyncio.wait_for(queue.get(), timeout=_PING_INTERVAL_SECONDS)
                except TimeoutError:
                    yield {"event": "ping", "data": json.dumps({}, ensure_ascii=False)}
                    continue

                if item is _DONE:
                    break
                if isinstance(item, Exception):
                    raise item

                ev = item
                kind = ev.get("event")
                name = ev.get("name", "")
                data = ev.get("data", {})
                metadata = ev.get("metadata", {}) or {}
                node = metadata.get("langgraph_node", "")

                # 0) 每一步的開始與結果（只有帶 stream_steps 才有）：根圖的 on_chain_stream
                if kind == "on_chain_stream" and stream_steps and not ev.get("parent_ids"):
                    step = _task_chunk(data.get("chunk"))
                    if step is not None:
                        yield {"event": "step", "data": step}
                    continue

                # 1) LLM token stream → event: text
                #    **白名單**：只有帶 `@llm_reply_node` 宣告的節點，token 才外流給使用者。
                #    沒宣告一律丟掉（fail closed），理由見 `declare/llm_reply.py`。
                #    帶 `nostream` 標籤的模型呼叫一律不送（開放出口的迴圈，見 `dev.chat.open_exit`）：
                #    白名單只認節點名，create_agent 的模型節點在每個 flow 都叫 `model`
                if kind == "on_chat_model_stream":
                    if node not in llm_reply_nodes or TAG_NOSTREAM in (ev.get("tags") or ()):
                        continue
                    chunk = data.get("chunk")
                    # chunk 的 `.content` 不保證是字串，有些 provider 每個 token 都是
                    # content block 清單。不用 `extract_text` 的話前端會顯示 Python repr。
                    raw_content = getattr(chunk, "content", None) if chunk else None  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                    text = extract_text(raw_content) if raw_content else None
                    if text:
                        text_emitted = True
                        yield {
                            "event": "text",
                            "data": json.dumps({"chunk": text}, ensure_ascii=False),
                        }

                # 2) Tool start → event: tool { name, status: running }
                #    show_* tool 不發 tool 事件（避免 UI 顯示「正在執行 show_xxx」）
                elif kind == "on_tool_start":
                    if name.startswith("show_"):
                        continue
                    yield {
                        "event": "tool",
                        "data": json.dumps({"name": name, "status": "running"}, ensure_ascii=False),
                    }

                # 3) Tool end
                #    show_* tool → 攔截 output 發 event: ui
                #    其他 tool → event: tool { name, status: done, 結果摘要 }
                elif kind == "on_tool_end":
                    if name.startswith("show_"):
                        payload = _parse_tool_output(data.get("output"))
                        ui_type = name[len("show_"):]   # show_choice_list → choice_list
                        ui_id = f"{ui_type}_{ev.get('run_id', '')[:8]}"
                        text_emitted = True   # UI 也算「有內容送出」
                        yield {
                            "event": "ui",
                            "data": json.dumps(
                                {"id": ui_id, "type": ui_type, "payload": payload},
                                ensure_ascii=False,
                            ),
                        }
                    else:
                        result = _summarize_tool_result(_parse_tool_output(data.get("output")))
                        yield {
                            "event": "tool",
                            "data": json.dumps(
                                {"name": name, "status": "done", **result},
                                ensure_ascii=False,
                            ),
                        }

                # 4) 用戶端工具呼叫 → event: client_tool_call
                #
                #    伺服器執行不了它，所以不走 `on_tool_start`／`on_tool_end`（那兩個是
                #    進度指示，這個是請求）。在 `on_chain_end` 抓而不是
                #    `on_chat_model_end`：後者在 subgraph 裡的 metadata 不帶節點名，分辨
                #    不出是哪個節點，而內部抽取節點的 LLM 也可能呼叫工具。
                elif (kind == "on_chain_end" and client_names
                        and _has_client_tool_call(data, client_names)):
                    output = data.get("output") or {}
                    messages = output.get("messages", []) if isinstance(output, dict) else []
                    # 已確認的呼叫 id **從同一個 output 讀**，不另外查 state：確認閘門回傳
                    # `{confirmed_..., messages: [同一則 AIMessage]}`，兩者在同一個事件裡。
                    confirmed_ids = set(
                        output.get("confirmed_client_tool_call_ids") or []
                    ) if isinstance(output, dict) else set()
                    # 已經有結果的呼叫不送：前端帶結果回來的那一輪，原呼叫就在同一批 messages 裡
                    answered = answered_tool_call_ids(messages)
                    for msg in messages:
                        if msg.__class__.__name__ != "AIMessage":
                            continue
                        for call in (getattr(msg, "tool_calls", None) or []):  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                            cname = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                            if cname not in client_names:
                                continue
                            cid = call.get("id") if isinstance(call, dict) else getattr(call, "id", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                            cargs = call.get("args") if isinstance(call, dict) else getattr(call, "args", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                            # 去重的鍵：有 id 用 id，沒有就用（名字＋參數）。沒有 id 的呼叫
                            # 理論上不該出現，但出現時不能讓它繞過去重。
                            dedup_key = cid or f"{cname}:{json.dumps(cargs or {}, sort_keys=True, ensure_ascii=False)}"
                            if dedup_key in sent_client_calls or cid in answered:
                                continue
                            # **寫入類工具沒有確認就不發**：這是路由擋不住的那一半（見
                            # `dev.chat.confirm_gate`）。壓住不是「發過了」，所以不加進
                            # `sent_client_calls`，確認之後還要發。
                            if (needs_confirm(cname, self._client_tools_without_confirm)
                                    and cid not in confirmed_ids):
                                continue
                            sent_client_calls.add(dedup_key)
                            # 記去重的鍵而不是只記 id：沒有 id 的呼叫配不到 ToolMessage，
                            # 不記的話它留在歷史裡每一輪都會再送
                            newly_sent.append(dedup_key)
                            # 這一輪會在這之後結束，沒有文字是正常的，所以不設 `text_emitted`。
                            yield {
                                "event": "client_tool_call",
                                "data": json.dumps(
                                    {"id": cid, "name": cname, "args": cargs or {}},
                                    ensure_ascii=False,
                                ),
                            }

                # 5) 樣板回覆節點（無 LLM）：節點結束時發 text。
                #    flow 內部節點要求「在 subgraph 裡」（濾掉 flow 作為 parent 節點的
                #    那次重複事件）；parent 層節點相反，checkpoint_ns 一定是空的。
                elif kind == "on_chain_end" and (
                    (name in text_reply_nodes and _is_inner_node_event(metadata))
                    or (name in parent_text_reply_nodes and not _is_inner_node_event(metadata))
                ):
                    output = data.get("output") or {}
                    messages = output.get("messages", []) if isinstance(output, dict) else []
                    for msg in messages:
                        # 只取 AIMessage（不重複 emit human message）
                        if msg.__class__.__name__ != "AIMessage":
                            continue
                        # `.content` 可能是 content block 清單（模型輸出接到樣板回覆節點時，例：開放出口），
                        # 只送文字，不送 block 原形（thinking 這類 block 不該到前端）
                        content = extract_text(getattr(msg, "content", None))  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                        if content:
                            text_emitted = True
                            yield {
                                "event": "text",
                                "data": json.dumps({"chunk": content}, ensure_ascii=False),
                            }

            # stream 迴圈結束：可能真的跑完，也可能暫停在 interrupt()。兩種情況的事件流
            # 一樣（見 `_check_interrupted`），這裡才分岔。
            interrupt_payload = await self._check_interrupted(config)
            if interrupt_payload is not None:
                text_emitted = True   # interrupt payload 本身就是要給使用者看的內容
                yield {
                    "event": "interrupt",
                    "data": json.dumps(interrupt_payload, ensure_ascii=False),
                }
                logger.info(f"[IntentRouter:stream] interrupted | thread={thread_id}")
            else:
                await self._record_sent_client_calls(
                    config, start_values, sorted(sent_before) + newly_sent,
                )
                # 整輪都沒送出內容時不做保底回覆：aget_state 會撈到歷史 AIMessage，
                # 造成上一輪的殘影。
                if not text_emitted:
                    logger.warning(f"[IntentRouter:stream] no text emitted | thread={thread_id}")

                yield {"event": "done", "data": json.dumps({}, ensure_ascii=False)}
                logger.info(f"[IntentRouter:stream] complete | thread={thread_id}")

        except Exception as e:  # noqa: BLE001 — 最外層：SSE 串流，任何錯誤都要送出 error 事件收尾
            logger.exception(f"[IntentRouter:stream] error | thread={thread_id}")
            yield {
                "event": "error",
                "data": json.dumps({"message": str(e)}, ensure_ascii=False),
            }
        finally:
            # 涵蓋所有結束路徑（正常完成／斷線／例外）：確保 producer task 不會殘留
            if not producer.done():
                producer.cancel()
