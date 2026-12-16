"""trace 帶提示詞指紋（驗收 5）：模型呼叫的 callback metadata 有 `prompt.name`、`prompt.sha`。

用 callback 收 metadata：項目的追蹤（Langfuse、OTel 的 LangChain instrumentation）都經
callbacks 拿到同一份 metadata 再放上 span。kit 不依賴 OTel。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_classifier import INTENT_CLASSIFIER_PROMPT, LLMIntentClassifier
from dev.prompts import META_NAME, META_SHA, load_prompt

PROMPT = "---\nmodel: fake-model\n---\n你是假的助手，今天是 {{today}}。\n"


class MetadataRecorder(BaseCallbackHandler):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def on_chat_model_start(self, serialized: Any, messages: Any, **kwargs: Any) -> None:
        self.calls.append(dict(kwargs.get("metadata") or {}))


class ToolableFake(FakeMessagesListChatModel):
    """ReAct subgraph 會 bind_tools；假模型不管工具，照清單回。"""

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _prompt(tmp_path: Path):
    (tmp_path / "demo.system.prompt").write_text(PROMPT, encoding="utf-8")
    return load_prompt("demo.system", tmp_path)


def _assert_tagged(meta: dict[str, Any], name: str, sha: str) -> None:
    assert meta.get(META_NAME) == name, f"metadata 沒有 {META_NAME}：{sorted(meta)}"
    assert meta.get(META_SHA) == sha, f"metadata 的 {META_SHA} 不是 load_prompt 的指紋：{meta.get(META_SHA)}"


async def test_direct_call_with_traced_carries_name_and_sha(tmp_path: Path) -> None:
    prompt = _prompt(tmp_path)
    rendered = prompt.render(today="2026-01-01")
    recorder = MetadataRecorder()
    model = FakeMessagesListChatModel(responses=[AIMessage(content="好")])
    await rendered.traced(model).ainvoke(
        [rendered.message(), HumanMessage(content="嗨")], config={"callbacks": [recorder]})
    _assert_tagged(recorder.calls[0], "demo.system", prompt.sha)


async def test_react_subgraph_with_prompt_carries_name_and_sha(tmp_path: Path) -> None:
    prompt = _prompt(tmp_path)
    rendered = prompt.render(today="2026-01-01")
    recorder = MetadataRecorder()
    flow = build_react_subgraph(llm=ToolableFake(responses=[AIMessage(content="好")]),
                                tools=[], system_prompt=rendered)
    await flow.ainvoke({"messages": [HumanMessage(content="嗨")]},
                       config={"callbacks": [recorder], "metadata": {"outer": "假"}})
    meta = recorder.calls[0]
    _assert_tagged(meta, "demo.system", prompt.sha)
    # 跟 LangGraph 與呼叫端的 metadata 合併，不蓋掉
    assert meta["outer"] == "假" and meta["langgraph_node"] == "model"   # create_agent 的模型節點（舊名 agent）


async def test_react_subgraph_with_plain_string_is_unchanged(tmp_path: Path) -> None:
    recorder = MetadataRecorder()
    flow = build_react_subgraph(llm=ToolableFake(responses=[AIMessage(content="好")]),
                                tools=[], system_prompt="假的系統提示詞")
    await flow.ainvoke({"messages": [HumanMessage(content="嗨")]}, config={"callbacks": [recorder]})
    assert META_NAME not in recorder.calls[0]


async def test_intent_classifier_carries_kit_prompt_fingerprint() -> None:
    recorder = MetadataRecorder()
    llm = FakeMessagesListChatModel(
        responses=[AIMessage(content='{"intent": "greet", "confidence": 0.9}')], callbacks=[recorder])
    classifier = LLMIntentClassifier(
        intents=[{"name": "greet", "description": "打招呼", "examples": ["你好"]}], llm=llm)
    result = await classifier.classify("你好")
    assert result.name == "greet"
    _assert_tagged(recorder.calls[0], "chat.intent_classifier", INTENT_CLASSIFIER_PROMPT.sha)


def test_intent_classifier_prompt_text_is_unchanged_by_the_move() -> None:
    """搬成檔前後，送給模型的文字逐字相同。"""
    intents = [
        {"name": "greet", "description": "打招呼", "examples": ["你好", "嗨", "早安", "多的"]},
        {"name": "bye", "description": "道別", "examples": ["再見"]},
    ]
    intent_lines = "\n".join(
        f"- {i['name']}: {i['description']}（例如：{', '.join(i['examples'][:3])}）" for i in intents)
    names = ", ".join(i["name"] for i in intents)
    expected = f"""你是意圖分類器。根據使用者訊息，從以下意圖中選出最符合的一個。

意圖清單：
{intent_lines}

只回傳 JSON，格式如下，不要有其他文字：
{{"intent": "<意圖名稱>", "confidence": <0.0~1.0>}}

intent 必須是以下其中之一：{names}"""
    classifier = LLMIntentClassifier(intents=intents, llm=object())
    assert classifier._system_prompt.text == expected
