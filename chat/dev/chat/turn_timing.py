"""在行程內收一輪的節點耗時與模型用量，給 `record_turns` 寫進回答的耗時摘要。

## 為什麼在行程內收

一輪結束時向追蹤服務查 span 不可靠：span 是批次送出的，那一刻多半還沒到，查到空也不會
報錯。所以用 LangChain callback 在這一輪的執行事件裡直接收。

## 怎麼認節點、怎麼把模型呼叫歸給節點

- 節點：`on_chain_start` 的 run 名稱等於 `metadata["langgraph_node"]` 的那些。條件邊、
  寫入 channel 這類內部 run 也帶 `langgraph_node`，但名稱不同，不算
- 模型呼叫：沿 `parent_run_id` 往上找最近的節點。子圖裡的模型呼叫，事件 metadata 不一定
  帶外層節點名（`intent_router` 有記），所以不看 metadata，只看 run 的父子關係
- 子圖節點：名稱寫成 `外層/內層`。只是包住子圖、自己沒有模型呼叫也沒有工具呼叫的外層節點
  不列（它的時間已經在內層節點與總耗時裡）

## 工具呼叫怎麼記到節點

- create_agent 的 tools 節點：節點的 inputs 就是這一步要跑的工具呼叫（`tool_calls_of`），照它記
- 自寫節點裡呼叫的 LangChain tool：`on_tool_start` 沿 `parent_run_id` 歸給最近的節點，跟模型呼叫
  一樣看 run 的父子關係，所以平行節點、子圖內節點各歸各的。已經照 inputs 記過的 tools 節點不再記
- 不經 LangChain tool 的呼叫（自己的 client）：在節點裡呼叫 `report_tool_call` 或
  `areport_tool_call`，發 `TOOL_CALLED_EVENT`（LangChain custom event），歸給發出它的節點

收集器自己出錯不能讓那一輪失敗：每個 callback 都吞例外並標記壞掉，`summary()` 回
`None`，回答照寫、摘要為空。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.callbacks.manager import adispatch_custom_event, dispatch_custom_event
from langchain_core.runnables import RunnableConfig
from loguru import logger

from dev.chat.react_loop import CONTEXT_TRIMMED, CONTEXT_TRIMMED_EVENT, middleware_effect, tool_calls_of
from dev.record import NodeTiming, ToolCallTarget, TurnTiming

#: 自寫節點回報「呼叫了一個工具」的 custom event 名稱，`data` 是 `{"name": str, "args": Mapping}`
TOOL_CALLED_EVENT = "kit_tool_called"


def _tool_called_data(name: str, args: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(name, str) or not name:
        raise ValueError("report_tool_call 的 name 要是非空字串")
    return {"name": name, "args": dict(args or {})}


def report_tool_call(name: str, args: Mapping[str, Any] | None = None, *, config: RunnableConfig | None = None) -> None:
    """自寫節點回報一次不經 LangChain tool 的工具呼叫（例：自己的 client 打外部服務），記到這個節點。

    `args` 是這次呼叫的參數，收集器照標籤檔宣告的對象參數名取 `target`；不給就只記名字。
    在圖外呼叫（沒有正在跑的 run）不做事、不丟例外。async 節點用 `areport_tool_call`。
    經 LangChain tool 呼叫的不必回報，收集器自己會記；兩邊都報會記兩筆。
    """
    data = _tool_called_data(name, args)
    try:
        dispatch_custom_event(TOOL_CALLED_EVENT, data, config=config)
    except RuntimeError:
        # 不在任何 run 裡：沒有節點可記，回報不能讓呼叫端失敗
        logger.debug("[record] 圖外的工具呼叫回報，略過 | tool={}", name)


async def areport_tool_call(
    name: str, args: Mapping[str, Any] | None = None, *, config: RunnableConfig | None = None
) -> None:
    """`report_tool_call` 的 async 版，給 async 節點用。"""
    data = _tool_called_data(name, args)
    try:
        await adispatch_custom_event(TOOL_CALLED_EVENT, data, config=config)
    except RuntimeError:
        logger.debug("[record] 圖外的工具呼叫回報，略過 | tool={}", name)


@dataclass
class _NodeRun:
    name: str
    parent_node: UUID | None
    started: float
    ended: float | None = None
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    children: int = 0
    tool_calls: tuple[tuple[str, Mapping[str, Any]], ...] = ()
    #: tools 節點：工具呼叫已照 inputs 記好，節點內的 `on_tool_start` 不再記
    tools_from_inputs: bool = False
    effect: str | None = None


class TurnTimingCollector(BaseCallbackHandler):
    """一輪用一個。放進 graph config 的 `callbacks`，結束時呼叫 `summary()`。"""

    # 在事件迴圈裡同步跑：順序就是事件發生的順序，也不必上鎖
    run_inline = True
    raise_error = False

    def __init__(
        self, clock: Callable[[], float] = time.perf_counter, *, targets: Mapping[str, str] | None = None
    ) -> None:
        super().__init__()
        self._clock = clock
        #: 工具名 → 對象參數名（標籤檔 `[tools]` 的 `target`，經 manifest 給）。沒給的工具只記名字
        self.targets: Mapping[str, str] = dict(targets or {})
        self.started = clock()
        self._parents: dict[UUID, UUID | None] = {}
        self._nodes: dict[UUID, _NodeRun] = {}  # dict 保留插入順序＝開始順序
        self._llm_node: dict[UUID, UUID] = {}
        self._broken = False
        self._trimmed = False

    # ── 小工具 ────────────────────────────────────────────────────
    def _nearest_node(self, run_id: UUID | None) -> UUID | None:
        seen = 0
        while run_id is not None and seen < 10_000:
            if run_id in self._nodes:
                return run_id
            run_id = self._parents.get(run_id)
            seen += 1
        return None

    def _guard(self, what: str) -> None:
        if not self._broken:
            logger.exception("[record] 耗時摘要收集失敗，這一輪的摘要留空 | at={}", what)
        self._broken = True

    # ── chain：節點的開始與結束 ───────────────────────────────────
    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        name: str | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            self._parents[run_id] = parent_run_id
            node = (metadata or {}).get("langgraph_node")
            if node and name == node:
                parent = self._nearest_node(parent_run_id)
                if parent is not None:
                    self._nodes[parent].children += 1
                calls = tuple(tool_calls_of(inputs))
                self._nodes[run_id] = _NodeRun(
                    name=str(node),
                    parent_node=parent,
                    started=self._clock(),
                    tool_calls=calls,
                    tools_from_inputs=bool(calls),
                )
        except Exception:  # noqa: BLE001 — 收集器不得中斷這一輪
            self._guard("on_chain_start")

    def _end(self, run_id: UUID) -> None:
        try:
            run = self._nodes.get(run_id)
            if run is not None and run.ended is None:
                run.ended = self._clock()
        except Exception:  # noqa: BLE001
            self._guard("chain_end")

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        self._end(run_id)
        try:
            run = self._nodes.get(run_id)
            if run is not None:
                # 節點裡先發過的結果（`on_custom_event`）不被「節點輸出看不出結果」蓋掉
                run.effect = middleware_effect(run.name, outputs) or run.effect
        except Exception:  # noqa: BLE001
            self._guard("on_chain_end")

    def on_custom_event(self, name: str, data: Any, *, run_id: UUID, **kwargs: Any) -> None:
        """`dev.chat.react_loop` 的探針發的「送出的內容被裁剪」：記在發出它的節點（模型節點）上。

        `TOOL_CALLED_EVENT`（`report_tool_call`）：記成發出它的節點的一次工具呼叫。"""
        try:
            if name == TOOL_CALLED_EVENT:
                if isinstance(data, Mapping) and isinstance(data.get("name"), str):
                    args = data.get("args")
                    self._add_tool_call(run_id, data["name"], args if isinstance(args, Mapping) else {})
                return
            # 同一輪只記第一次：之後每次模型呼叫多半都還在裁，領域層一句就夠
            if name == CONTEXT_TRIMMED_EVENT and not self._trimmed:
                node = self._nearest_node(run_id)
                if node is not None:
                    self._nodes[node].effect = CONTEXT_TRIMMED
                    self._trimmed = True
        except Exception:  # noqa: BLE001
            self._guard("on_custom_event")

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        # interrupt 也走這裡（GraphInterrupt）：節點停在那一刻，耗時算到那一刻
        self._end(run_id)

    # ── 其他 run：只記父子關係，模型呼叫可能包在工具或 chain 裡 ──
    def _link(self, run_id: UUID, parent_run_id: UUID | None) -> None:
        try:
            self._parents[run_id] = parent_run_id
        except Exception:  # noqa: BLE001
            self._guard("link")

    def _add_tool_call(self, run_id: UUID | None, tool: str, args: Mapping[str, Any]) -> None:
        node = self._nearest_node(run_id)
        if node is None:
            return
        run = self._nodes[node]
        if not run.tools_from_inputs:
            run.tool_calls = (*run.tool_calls, (tool, args))

    def on_tool_start(
        self,
        serialized: Any,
        input_str: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        name: str | None = None,
        inputs: Any = None,
        **kwargs: Any,
    ) -> None:
        """自寫節點裡呼叫的 LangChain tool：記到最近的節點（tools 節點照 inputs 記過，不重記）。"""
        self._link(run_id, parent_run_id)
        try:
            tool = name or (serialized or {}).get("name")
            if isinstance(tool, str) and tool:
                self._add_tool_call(parent_run_id, tool, inputs if isinstance(inputs, Mapping) else {})
        except Exception:  # noqa: BLE001
            self._guard("on_tool_start")

    def on_retriever_start(
        self, serialized: Any, query: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kwargs: Any
    ) -> None:
        self._link(run_id, parent_run_id)

    # ── 模型呼叫 ──────────────────────────────────────────────────
    def _llm_start(self, run_id: UUID, parent_run_id: UUID | None) -> None:
        try:
            self._parents[run_id] = parent_run_id
            node = self._nearest_node(parent_run_id)
            if node is not None:
                self._nodes[node].model_calls += 1
                self._llm_node[run_id] = node
        except Exception:  # noqa: BLE001
            self._guard("llm_start")

    def on_chat_model_start(
        self, serialized: Any, messages: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kwargs: Any
    ) -> None:
        self._llm_start(run_id, parent_run_id)

    def on_llm_start(
        self, serialized: Any, prompts: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kwargs: Any
    ) -> None:
        self._llm_start(run_id, parent_run_id)

    def on_llm_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            node = self._llm_node.get(run_id)
            if node is None:
                return
            input_tokens, output_tokens = _usage(response)
            run = self._nodes[node]
            run.input_tokens += input_tokens
            run.output_tokens += output_tokens
        except Exception:  # noqa: BLE001
            self._guard("on_llm_end")

    # ── 結果 ──────────────────────────────────────────────────────
    def summary(self) -> TurnTiming | None:
        """這一輪的摘要；收集途中出過錯回 `None`。"""
        if self._broken:
            return None
        now = self._clock()
        nodes: list[NodeTiming] = []
        for run_id, run in self._nodes.items():
            # 只是包住子圖的外層節點不列，自己有模型或工具呼叫的才留（不然 token、工具呼叫會不見）
            if run.children and not run.model_calls and not run.tool_calls:
                continue
            nodes.append(self._timing(run_id, run, now))
        return TurnTiming(total_ms=_ms(now - self.started), nodes=tuple(nodes))

    def node_runs(self) -> list[NodeTiming] | None:
        """每一次走過的節點，依開始順序，含只包住子圖的外層節點；收集途中出過錯回 `None`。

        執行核心拿它填 `STEP_FINISHED` 的耗時與 token：與 `summary()` 是同一份資料，
        同一個節點的數字兩邊相同。還沒結束的節點算到現在。
        """
        if self._broken:
            return None
        now = self._clock()
        return [self._timing(run_id, run, now) for run_id, run in self._nodes.items()]

    def _timing(self, run_id: UUID, run: _NodeRun, now: float) -> NodeTiming:
        return NodeTiming(
            node=self._path(run_id),
            duration_ms=_ms((run.ended if run.ended is not None else now) - run.started),
            model_calls=run.model_calls,
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            tool_calls=tuple(ToolCallTarget(name, self._target(name, args)) for name, args in run.tool_calls),
            effect=run.effect,
        )

    def _target(self, tool: str, args: Mapping[str, Any]) -> str | None:
        """對象參數的值，轉成字串；標籤檔沒宣告對象參數、或這次呼叫沒給，回 None。"""
        param = self.targets.get(tool)
        value = args.get(param) if param else None
        return None if value is None else str(value)

    def _path(self, run_id: UUID) -> str:
        names: list[str] = []
        current: UUID | None = run_id
        while current is not None and len(names) < 100:
            run = self._nodes[current]
            names.append(run.name)
            current = run.parent_node
        return "/".join(reversed(names))


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def _usage(response: Any) -> tuple[int, int]:
    """從 `LLMResult` 取輸入、輸出 token。先看訊息的 `usage_metadata`，沒有再看 `llm_output`。"""
    input_tokens = output_tokens = 0
    found = False
    for generations in getattr(response, "generations", None) or []:
        for gen in generations:
            usage = getattr(getattr(gen, "message", None), "usage_metadata", None)
            if usage:
                found = True
                input_tokens += int(usage.get("input_tokens") or 0)
                output_tokens += int(usage.get("output_tokens") or 0)
    if found:
        return input_tokens, output_tokens
    llm_output = getattr(response, "llm_output", None) or {}
    usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
    if isinstance(usage, dict):
        input_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return input_tokens, output_tokens


__all__ = ["TOOL_CALLED_EVENT", "TurnTimingCollector", "areport_tool_call", "report_tool_call"]
