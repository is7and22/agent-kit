"""假 agent：兩個節點、一條條件邊、兩個分組。名詞一律中性。conftest 把本目錄放進 sys.path。"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

LABELS = """\
[groups.intake]
label = "接收"

[groups.answer]
label = "回答"

[nodes.classify]
label = "判斷問題"
domain = "通用"
group = "intake"

[nodes.reply]
label = "回覆"
domain = "通用"
group = "answer"
emits = ["user"]

[routes.pick_route]
label = "要回覆嗎？"
"""


class _State(TypedDict, total=False):
    text: str


def pick_route(state: _State) -> str:
    return "reply" if state.get("text") else END


def build_graph() -> Any:
    def classify(state: _State) -> _State:
        return {"text": state.get("text", "")}

    def reply(state: _State) -> _State:
        return {"text": "好"}

    builder = StateGraph(_State)
    builder.add_node("classify", classify)
    builder.add_node("reply", reply)
    builder.add_edge(START, "classify")
    builder.add_conditional_edges("classify", pick_route, ["reply", END])
    builder.add_edge("reply", END)
    return builder.compile()
