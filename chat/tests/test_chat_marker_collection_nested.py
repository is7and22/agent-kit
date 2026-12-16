"""marker 蒐集必須**遞迴進巢狀 subgraph**。

守的失效：flow 把 `build_react_subgraph()` 的結果再掛成自己的 `chat` 節點，而
`@llm_reply_node` 貼在那張 subgraph **內部**的 `agent` 節點上。蒐集只遍歷最上層時，
`agent` 從來沒進白名單，`IntentRouter._stream` 把每個 token 都丟掉：使用者的訊息
送到了、run 跑完了、畫面上一個字都沒有，log 只有一行 `no text emitted` warning。

`metadata['langgraph_node']` 回的正是內層的 `agent`，所以白名單與事件用的是同一種
名字，只差在有沒有被收集到。
"""
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from langgraph.checkpoint.memory import MemorySaver

from dev.chat.declare import collect_llm_reply_nodes, collect_text_reply_nodes, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState


class _Bindable(FakeListChatModel):
    """`build_react_subgraph` 會 `bind_tools`，而 `FakeListChatModel` 沒實作它。"""

    def bind_tools(self, tools, **kwargs):
        return self


def _nested_flow():
    """示範 flow：react subgraph 掛成外層的 `chat` 節點，旁邊再接一個樣板回覆節點。"""
    from dev.chat.flow_builders import build_react_subgraph

    chat = build_react_subgraph(llm=_Bindable(responses=["好"]), tools=[],
                                system_prompt="你是助理。", name_for_log="nested")

    @text_reply_node
    async def confirm_gate_node(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="已記下。")]}

    builder = StateGraph(ChatState)
    builder.add_node("chat", chat)
    builder.add_node("confirm_gate", confirm_gate_node)
    builder.add_edge(START, "chat")
    builder.add_edge("chat", "confirm_gate")
    builder.add_edge("confirm_gate", END)
    return builder.compile()


def test_巢狀_flow_的_llm_節點收得到():
    """`model` 在 `chat` subgraph 裡面，必須收得到。

    **斷言的是 `IntentRouter.llm_reply_nodes`，不是直接呼叫 collector。** 那個
    property 才是 `_stream` 實際用的東西；直接呼叫 collector 的話，「遞迴有沒有在
    正確的呼叫點打開」這一半就沒被驗到（遞迴開在共用底層會連 parent-level 那份也
    一起遞迴，於是同一段文字發兩次）。
    """
    g = _nested_flow()
    # 先釘住它真的是巢狀的：改成扁平的話這條就不再守它要守的東西，應該紅。
    top = {n for n in g.nodes if not n.startswith("__")}
    assert "chat" in top, f"示範 flow 不再把 react subgraph 掛成 chat 節點了：{sorted(top)}"
    assert "model" not in top, "model 變成最上層節點了：這條測試驗的巢狀情形已不存在"

    router = IntentRouter(
        flows={"nested": g}, default_flow="nested",
        checkpointer=MemorySaver(), confidence_threshold=0.5,
    )
    assert "model" in router.llm_reply_nodes   # create_agent 的模型節點（舊名 agent）


def test_外層的_text_reply_節點照樣收得到():
    """遞迴不該弄壞原本就會收的那些。"""
    router = IntentRouter(
        flows={"nested": _nested_flow()}, default_flow="nested",
        checkpointer=MemorySaver(), confidence_threshold=0.5,
    )
    assert "confirm_gate" in router.text_reply_nodes


def test_parent_level_的蒐集必須保持只掃最上層():
    """`IntentRouter._stream` 另外有一份 `parent_text_reply_nodes`，刻意只掃 parent
    graph 的最上層：那些節點天生沒有 `checkpoint_ns`，不套 `_is_inner_node_event()`
    的「同名兩次」過濾。

    遞迴若一律生效，flow 自己的內部節點名也會進那一份，繞過過濾，**同一段文字發
    兩次**。所以預設不遞迴是正確的語意。這條測試把那個預設釘住。
    """
    @text_reply_node
    async def leaf_node(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="x")]}

    leaf = StateGraph(ChatState)
    leaf.add_node("leaf", leaf_node)
    leaf.add_edge(START, "leaf")
    leaf.add_edge("leaf", END)

    parent = StateGraph(ChatState)
    parent.add_node("wrapper", leaf.compile())
    parent.add_edge(START, "wrapper")
    parent.add_edge("wrapper", END)
    g = parent.compile()

    assert collect_text_reply_nodes(g) == set(), "預設不該往下掃"
    assert collect_text_reply_nodes(g, recursive=True) == {"leaf"}, "開了就要掃到"


def test_任意深度都收得到():
    """三層：parent → mid → leaf。只修一層的話這條會紅。"""

    @text_reply_node
    async def leaf_node(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="x")]}

    leaf = StateGraph(ChatState)
    leaf.add_node("leaf", leaf_node)
    leaf.add_edge(START, "leaf")
    leaf.add_edge("leaf", END)

    mid = StateGraph(ChatState)
    mid.add_node("mid", leaf.compile())
    mid.add_edge(START, "mid")
    mid.add_edge("mid", END)

    parent = StateGraph(ChatState)
    parent.add_node("outer", mid.compile())
    parent.add_edge(START, "outer")
    parent.add_edge("outer", END)

    assert collect_text_reply_nodes(parent.compile(), recursive=True) == {"leaf"}


def test_沒有_marker_的節點不會被收進來():
    """遞迴不是「把所有節點名都收進來」：那會讓白名單失去意義，而白名單存在的理由
    正是擋住內部抽取節點的 LLM 輸出外流。"""

    async def internal_node(state: ChatState) -> dict:
        return {}

    inner = StateGraph(ChatState)
    inner.add_node("internal", internal_node)
    inner.add_edge(START, "internal")
    inner.add_edge("internal", END)

    parent = StateGraph(ChatState)
    parent.add_node("wrapper", inner.compile())
    parent.add_edge(START, "wrapper")
    parent.add_edge("wrapper", END)

    assert collect_llm_reply_nodes(parent.compile(), recursive=True) == set()
    assert collect_text_reply_nodes(parent.compile(), recursive=True) == set()
