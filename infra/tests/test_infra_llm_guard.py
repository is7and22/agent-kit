"""模型呼叫的護欄：每種呼叫方式都遮、都還原，遮不成就不送。人名與號碼都是虛構的。"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from langchain_core.caches import InMemoryCache
from langchain_core.callbacks import AsyncCallbackHandler, BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import START, MessagesState, StateGraph
from pydantic import BaseModel, Field

from dev.contracts.model_guard import Masked, MaskingFailed, OutputIssue, OutputRejected, guard_parts
from dev.infra.autoconfig import autoconfigure
from dev.infra.llm_factory import LlmRoles
from dev.infra.llm_fake import FakeToolCallingModel
from dev.infra.llm_guard import COMMON_PATTERNS, ISSUES_KEY, FakeMasker, ModelGuard, RegexMasker
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm

NAME = "測試甲"
OTHER = '假名"乙'   # 帶引號：還原進 JSON 時要跳脫
ASK = f"請聯絡{NAME}"


class Recorder(BaseChatModel):
    """記下收到的內容，把最後一則訊息的文字原樣回來；綁了工具就放進第一個工具的參數。"""

    seen: list[Any] = Field(default_factory=list)
    step: int = 3   # 串流每段幾個字，小到一定會把代號切開

    @property
    def _llm_type(self) -> str:
        return "recorder"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools])

    def _record(self, messages: list[BaseMessage], kwargs: dict[str, Any]) -> tuple[str, str | None]:
        self.seen.append([m.model_dump() for m in messages])
        tools = kwargs.get("tools")
        return str(messages[-1].content), tools[0]["function"]["name"] if tools else None

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        text, name = self._record(messages, kwargs)
        message = AIMessage(text) if name is None else AIMessage(
            "", tool_calls=[{"name": name, "args": {"who": text}, "id": "call_1"}])
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(self, messages: Any, stop: Any = None, run_manager: Any = None,
                **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        text, name = self._record(messages, kwargs)
        whole = text if name is None else json.dumps({"who": text}, ensure_ascii=False)
        for i in range(0, len(whole), self.step):
            part = whole[i:i + self.step]
            message = AIMessageChunk(part) if name is None else AIMessageChunk("", tool_call_chunks=[
                {"name": name if i == 0 else None, "args": part, "id": "call_1" if i == 0 else None, "index": 0}])
            chunk = ChatGenerationChunk(message=message)
            if run_manager:
                run_manager.on_llm_new_token(part, chunk=chunk)
            yield chunk


class AsyncRecorder(Recorder):
    """另外有自己的 `_astream`，跟 kit 造的 OpenAI 相容模型一樣。"""

    async def _astream(self, messages: Any, stop: Any = None, run_manager: Any = None,
                       **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        for chunk in self._stream(messages, stop, None, **kwargs):
            if run_manager:
                await run_manager.on_llm_new_token(chunk.message.content, chunk=chunk)
            yield chunk


class Contact(BaseModel):
    """要聯絡的人。"""

    who: str


@tool
def contact(who: str) -> str:
    """聯絡某人。"""
    return who


def _guard(**kwargs: Any) -> ModelGuard:
    return ModelGuard(FakeMasker({NAME: "PERSON", OTHER: "PERSON"}), **kwargs)


def _sent(model: Any) -> str:
    assert model.seen, "模型沒有被呼叫"
    return json.dumps(model.seen, ensure_ascii=False, default=str)


def _hidden(model: Any) -> None:
    assert NAME not in _sent(model) and "[PERSON_" in _sent(model)


@pytest.fixture(params=[Recorder, AsyncRecorder])
def model(request: pytest.FixtureRequest) -> Any:
    return _guard().wrap(request.param())


# ── 每種呼叫方式各一條 ───────────────────────────────────────────────


async def test_invoke(model: Any) -> None:
    assert model.invoke(ASK).content == ASK
    assert (await model.ainvoke(ASK)).content == ASK
    assert [m.content for m in model.batch([ASK, ASK])] == [ASK, ASK]
    assert len(model.seen) == 4
    _hidden(model)


async def test_stream(model: Any) -> None:
    assert "".join(c.content for c in model.stream(ASK)) == ASK
    assert "".join([c.content async for c in model.astream(ASK)]) == ASK
    _hidden(model)


async def test_structured_output(model: Any) -> None:
    ask = model.with_structured_output(Contact)
    assert ask.invoke(ASK) == Contact(who=ASK)
    assert await ask.ainvoke(ASK) == Contact(who=ASK)
    assert list(ask.stream(ASK))[-1] == Contact(who=ASK)
    assert [c async for c in ask.astream(ASK)][-1] == Contact(who=ASK)
    _hidden(model)


@pytest.mark.parametrize("who", [NAME, OTHER])
async def test_tool_call_arguments(model: Any, who: str) -> None:
    """模型回的參數要還原；下一輪把同一個呼叫送回去時要再遮一次。"""
    bound = model.bind_tools([contact])
    for reply in (bound.invoke(who), await bound.ainvoke(who)):
        assert reply.tool_calls[0]["args"] == {"who": who}
    whole: Any = None
    async for chunk in bound.astream(who):
        whole = chunk if whole is None else whole + chunk
    assert whole.tool_calls[0]["args"] == {"who": who}

    model.seen.clear()
    raw = {"function": {"name": "contact", "arguments": json.dumps({"who": who})}, "id": "call_1", "type": "function"}
    model.invoke([
        AIMessage("", tool_calls=[{"name": "contact", "args": {"who": who, who: [who]}, "id": "call_1"}],
                  additional_kwargs={"tool_calls": [raw]}),
        ToolMessage(json.dumps({"result": NAME}), tool_call_id="call_1"),   # 預設輸出是 \uXXXX
        HumanMessage([{"type": "text", "text": NAME}], name=NAME),
    ])
    first, second, third = model.seen[0]
    assert "PERSON_" in first["tool_calls"][0]["args"]["who"]
    for text in (NAME, json.dumps(NAME)[1:-1], OTHER, "乙", json.dumps("乙")[1:-1]):
        assert text not in _sent(model)
    code = third["content"][0]["text"]
    assert third["name"] == code and json.loads(second["content"]) == {"result": code}   # 同一個值同一個代號


async def test_same_value_same_code_across_calls_of_the_same_guard() -> None:
    guard = _guard()
    a, b = guard.wrap(Recorder()), guard.wrap(AsyncRecorder())
    a.invoke(NAME)
    await b.ainvoke(NAME)
    assert a.seen[0][0]["content"] == b.seen[0][0]["content"]   # type: ignore[attr-defined]


def test_callbacks_and_graph_streaming_get_restored_text(model: Any) -> None:
    """圖的 messages 串流吃的是 callbacks，不是節點的回傳值。"""

    class Tokens(BaseCallbackHandler):
        got = ""

        def on_llm_new_token(self, token: Any, **kwargs: Any) -> None:
            self.got += token

    tokens = Tokens()
    for _ in model.stream(ASK, config={"callbacks": [tokens]}):
        pass
    assert tokens.got == ASK
    tokens.got = ""
    model.invoke(ASK, config={"callbacks": [tokens]}, stream=True)
    assert tokens.got == ASK

    builder = StateGraph(MessagesState)
    builder.add_node("reply", lambda state: {"messages": [model.invoke(state["messages"])]})
    builder.add_edge(START, "reply")
    parts = builder.compile().stream({"messages": [HumanMessage(ASK)]}, stream_mode="messages")
    assert "".join(c.content for c, _ in parts if isinstance(c, AIMessageChunk)) == ASK


async def test_event_streaming() -> None:
    model: Any = _guard().wrap(AsyncRecorder())
    events = [e async for e in model.astream_events(ASK, version="v2")]
    assert "".join(e["data"]["chunk"].content for e in events if e["event"] == "on_chat_model_stream") == ASK
    _hidden(model)


class NativeEvents(Recorder):
    """供應商自己的事件串流，不經過 `_stream`。"""

    def _stream_chat_model_events(self, messages: Any, **kwargs: Any) -> Iterator[Any]:
        raise AssertionError("繞過護欄了")

    async def _astream_chat_model_events(self, messages: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise AssertionError("繞過護欄了")
        yield


async def test_event_bridge_does_not_leak_codes_to_token_callbacks(model: Any) -> None:
    """這條路徑會把 run_manager 交給 `_stream`，內層拿到就會自己送出還原前的 token。"""

    class Tokens(AsyncCallbackHandler):
        def __init__(self) -> None:
            self.got = ""

        async def on_llm_new_token(self, token: Any, **kwargs: Any) -> None:
            self.got += token

    tokens = Tokens()
    stream = await model.astream_events(ASK, version="v3", config={"callbacks": [tokens]})
    assert await stream.text == ASK
    assert tokens.got == ASK


async def test_native_event_stream_cannot_bypass() -> None:
    model: Any = _guard().wrap(NativeEvents())
    assert str(model.stream_events(ASK, version="v3").text) == ASK
    stream = await model.astream_events(ASK, version="v3")
    assert await stream.text == ASK
    assert len(model.seen) == 2
    _hidden(model)


def test_token_counting_is_masked_too() -> None:
    class Counts(Recorder):
        def get_num_tokens(self, text: str) -> int:
            self.seen.append(text)
            return len(text)

    model: Any = _guard().wrap(Counts())
    model.get_num_tokens(ASK)
    model.get_num_tokens_from_messages([HumanMessage(ASK)])
    assert len(model.seen) == 2
    _hidden(model)


def test_changing_settings_keeps_the_guard() -> None:
    """改設定會重新造實例，護欄不能跟著不見，改的值也要生效。"""
    model: Any = _guard().wrap(Recorder())
    copy = model.model_copy(update={"step": 1})
    assert copy.invoke(ASK).content == ASK
    assert len(list(copy.stream("字字字字"))) >= 4
    _hidden(copy)
    rebuilt = type(model)(step=2)
    assert guard_parts(rebuilt) and rebuilt.invoke(ASK).content == ASK
    _hidden(rebuilt)


def test_images_pass_through_and_text_beside_them_is_masked() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA0912345678"}}
    model: Any = ModelGuard(RegexMasker(COMMON_PATTERNS)).wrap(Recorder())
    model.invoke([HumanMessage([image, {"type": "text", "text": "電話 0912345678"}])])
    sent = model.seen[0][0]["content"]
    assert sent[0] == image and "0912345678" not in sent[1]["text"]


def _rules() -> Any:
    return ModelGuard(RegexMasker(COMMON_PATTERNS)).wrap(Recorder())


PHONE = 13800000000


@pytest.mark.parametrize("message", [
    HumanMessage("\n".join(["0912345678"] * 30)),   # 長得像 base64
    HumanMessage([{"type": "text", "text": "\n".join(["0912345678"] * 30)}]),
    HumanMessage([{"type": "document", "source": {"type": "text", "data": "0912345678"}}]),
    HumanMessage([{"type": "non_standard", "value": {"id": "0912345678", "0912345678": 1}}]),
    AIMessage("", tool_calls=[{"name": "contact", "args": {"phone": PHONE}, "id": "c"}]),
    ToolMessage(json.dumps({"phone": PHONE, "n": "a\nb"}), tool_call_id="c"),
    ToolMessage(json.dumps({"phone": PHONE, "n": "ab"}), tool_call_id="c"),
    AIMessage("", additional_kwargs={"tool_calls": [{"id": "c", "type": "function", "function": {
        "name": "contact", "arguments": json.dumps({"phone": PHONE})}}]}),
], ids=["lines", "block-lines", "text-document", "nested-id", "int-arg", "json-escaped", "json", "raw-arguments"])
def test_numbers_are_masked_wherever_they_sit(message: BaseMessage) -> None:
    model = _rules()
    model.invoke([message, HumanMessage("好")])
    sent = _sent(model)
    assert "0912345678" not in sent and str(PHONE) not in sent and "[PHONE_" in sent


def test_masked_json_is_still_json_and_untouched_json_is_byte_identical() -> None:
    model = _rules()
    plain = '{"a":1.0,  "b":"x\\ny"}'
    model.invoke([ToolMessage(json.dumps({"phone": PHONE}), tool_call_id="c"), HumanMessage(plain)])
    first, second = model.seen[0]
    assert json.loads(first["content"])["phone"].startswith("[PHONE_") and second["content"] == plain


def test_rare_character_names_in_embedded_json() -> None:
    name = "\U00020bb7田"
    model: Any = ModelGuard(FakeMasker({name: "PERSON"})).wrap(Recorder())
    text = "結果：" + json.dumps({"n": name})   # 夾在文字裡，成對的 surrogate
    assert name in model.invoke(text).content
    assert "[PERSON_" in _sent(model)


def test_text_that_looks_like_a_code_is_left_alone() -> None:
    model: Any = _guard().wrap(Recorder())
    text = f"<PERSON_0> 是範例；{NAME}"
    assert model.invoke(text).content == text


def test_label_changes_do_not_change_the_code() -> None:
    class Wavers:
        kinds = iter(["PERSON", "ORG"])

        def mask(self, text: str) -> Masked:
            kind = next(self.kinds)
            return Masked(text.replace(NAME, f"<{kind}>"), {f"<{kind}>": NAME})

    model: Any = ModelGuard(Wavers()).wrap(Recorder())
    model.invoke([HumanMessage(f"{NAME}一"), HumanMessage(f"{NAME}二")])
    one, two = (m["content"] for m in model.seen[0])
    assert one[:-1] == two[:-1]


async def test_models_that_return_plain_iterators() -> None:
    class Plain(Recorder):
        def _stream(self, *args: Any, **kwargs: Any) -> Any:
            return iter(list(super()._stream(*args, **kwargs)))

    assert "".join(c.content for c in _guard().wrap(Plain()).stream(ASK)) == ASK


def test_stream_that_switches_from_text_to_blocks_mid_code() -> None:
    class Switches(Recorder):
        def _stream(self, messages: Any, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
            code = str(messages[-1].content)
            for part in (code[:9], [{"type": "text", "text": code[9:], "index": 0}]):
                yield ChatGenerationChunk(message=AIMessageChunk(part))

    assert "".join(str(c.text) for c in _guard().wrap(Switches()).stream(NAME)) == NAME


def test_plain_text_response_format_is_not_escaped() -> None:
    model: Any = _guard().wrap(Recorder())
    assert model.invoke(OTHER, response_format={"type": "text"}).content == OTHER
    as_json = model.invoke(json.dumps({"who": OTHER}), response_format={"type": "json_object"})
    assert json.loads(as_json.content) == {"who": OTHER}


def test_cached_reply_of_an_unguarded_model_does_not_skip_the_check() -> None:
    cache = InMemoryCache()
    Recorder(cache=cache).invoke(ASK)
    checked = _guard(output_checks=[lambda m: OutputIssue("不行")]).wrap(Recorder(cache=cache))
    with pytest.raises(OutputRejected):
        checked.invoke(ASK)


# ── 真的 OpenAI 相容模型，看 HTTP 送出去的內容 ───────────────────────


def _openai(guard: ModelGuard, bodies: list[str]) -> Any:
    def answer(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content.decode())
        body = json.loads(request.content)
        code = body["messages"][-1]["content"]
        text = json.dumps({"who": code}) if "response_format" in body else code
        base = {"id": "r1", "created": 0, "model": "m"}
        if not body.get("stream"):
            return httpx.Response(200, json={**base, "object": "chat.completion", "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})
        deltas = [{"index": 0, "delta": {"role": "assistant", "content": text[i:i + 4]}, "finish_reason": None}
                  for i in range(0, len(text), 4)] + [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        lines = [json.dumps({**base, "object": "chat.completion.chunk", "choices": [d]}) for d in deltas]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(f"data: {x}\n\n" for x in [*lines, "[DONE]"]))

    spec = LlmSpec(LlmProvider.OPENAI_COMPATIBLE, "m", "test-key", "https://llm.example.org/v1")
    llm: Any = build_llm(spec)
    llm = type(llm)(
        model="m", api_key="test-key", base_url=spec.api_base,
        http_client=httpx.Client(transport=httpx.MockTransport(answer)),
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    return guard.wrap(llm)


async def test_openai_compatible_model_end_to_end() -> None:
    bodies: list[str] = []
    llm = _openai(_guard(), bodies)
    assert llm.invoke(NAME).content == NAME
    assert (await llm.ainvoke(NAME)).content == NAME
    assert "".join([c.content async for c in llm.astream(NAME)]) == NAME
    for method in ("json_schema", "json_mode"):   # json_schema 的結果在 additional_kwargs["parsed"]
        ask = llm.with_structured_output(Contact, method=method)
        assert ask.invoke(OTHER) == Contact(who=OTHER)
        assert await ask.ainvoke(OTHER) == Contact(who=OTHER)
        assert [c async for c in ask.astream(OTHER)][-1] == Contact(who=OTHER)
    assert len(bodies) == 9
    for body in bodies:
        text = json.dumps(json.loads(body), ensure_ascii=False)
        assert "[PERSON_" in text and NAME not in text and "乙" not in text


# ── 遮不成就不送 ─────────────────────────────────────────────────────


class _Returns:
    def __init__(self, value: Any) -> None:
        self.value = value

    def mask(self, text: str) -> Any:
        return self.value


@pytest.mark.parametrize("masker", [
    FakeMasker({}, error=ConnectionError("辨識服務連不上")),
    _Returns(None),
    _Returns(Masked("<P_1>", {"<P_1>": ""})),
], ids=["raises", "wrong-type", "empty-value"])
async def test_masking_failure_never_reaches_the_model(masker: Any) -> None:
    for cls in (Recorder, AsyncRecorder):
        model: Any = ModelGuard(masker).wrap(cls())
        bound = model.bind_tools([contact])
        for call in (model.invoke, bound.invoke, model.with_structured_output(Contact).invoke,
                     lambda x: list(model.stream(x)), model.get_num_tokens):
            with pytest.raises(MaskingFailed, match="模型沒有被呼叫"):
                call(ASK)
        with pytest.raises(MaskingFailed):
            await model.ainvoke(ASK)
        with pytest.raises(MaskingFailed):
            [c async for c in model.astream(ASK)]
        assert model.seen == []


# ── 輸出檢查 ─────────────────────────────────────────────────────────


async def test_rejected_output_never_reaches_the_node(model: Any) -> None:
    seen: list[str] = []

    def no_contact(message: AIMessage) -> OutputIssue | None:
        seen.append(str(message.content))
        return OutputIssue("不得提供聯絡方式")

    class Tokens(AsyncCallbackHandler):
        got: list[str] = []

        async def on_llm_new_token(self, token: Any, **kwargs: Any) -> None:
            self.got.append(token)

    checked = _guard(output_checks=[no_contact]).wrap(type(model)._unguarded_class())
    with pytest.raises(OutputRejected, match="不得提供聯絡方式"):
        checked.invoke(ASK)
    with pytest.raises(OutputRejected):
        await checked.ainvoke(ASK)
    tokens = Tokens()
    got: list[Any] = []
    with pytest.raises(OutputRejected):
        async for chunk in checked.astream(ASK, config={"callbacks": [tokens]}):
            got.append(chunk)
    assert got == [] and tokens.got == []
    assert len(seen) == 3 and not any(NAME in s for s in seen)   # 檢查看到的是代號


async def test_flagged_output_is_delivered_with_the_rule(model: Any) -> None:
    checked = _guard(output_checks=[lambda m: OutputIssue("語氣", reject=False), lambda m: None]).wrap(
        type(model)._unguarded_class())
    reply = checked.invoke(ASK)
    assert (reply.content, reply.response_metadata[ISSUES_KEY]) == (ASK, ["語氣"])
    whole: Any = None
    async for chunk in checked.astream(ASK):
        whole = chunk if whole is None else whole + chunk
    assert (whole.content, whole.response_metadata[ISSUES_KEY]) == (ASK, ["語氣"])


# ── 發放、包覆與預設規則 ─────────────────────────────────────────────


SPEC = LlmSpec(LlmProvider.OPENAI_COMPATIBLE, "m", "test-key", "https://llm.example.org/v1")


def test_roles_hand_out_guarded_models_only_when_asked() -> None:
    guarded = LlmRoles({"agent": SPEC}, guard=_guard()).get("agent")
    plain = LlmRoles({"agent": SPEC}).get("agent")
    assert guard_parts(guarded) == ("個資遮罩",) and guard_parts(plain) == ()
    assert isinstance(guarded, type(plain)) and type(plain) is type(build_llm(SPEC))


async def test_autoconfigure_hands_out_a_guarded_model() -> None:
    rest = {"mcp", "checkpointer", "jwt", "log"}
    async with autoconfigure(env={"LLM_FAKE": "1"}, disable=rest, llm_guard=_guard()) as infra:
        assert guard_parts(infra.llm)
    with pytest.raises(ValueError, match="wrap"):
        async with autoconfigure(env={}, disable=rest, llm=FakeToolCallingModel(), llm_guard=_guard()):
            pass


def test_wrap_rejects_what_it_cannot_guard() -> None:
    guard = _guard()
    with pytest.raises(TypeError, match="包好之後"):
        guard.wrap(Recorder().bind_tools([contact]))
    with pytest.raises(ValueError, match="已經帶護欄"):
        guard.wrap(guard.wrap(Recorder()))
    with pytest.raises(ValueError, match="至少"):
        ModelGuard()


@pytest.mark.parametrize("value", [
    "someone@mail.example.org", "0912-345-678", "0912345678", "+886 912 345 678", "13800000000",
    "A123456789", "11010119900101001X",
])
def test_common_patterns(value: str) -> None:
    found = RegexMasker(COMMON_PATTERNS).mask(f"資料是{value}，謝謝")
    assert list(found.codes.values()) == [value] and value not in found.text


def test_common_patterns_leave_ordinary_numbers_alone() -> None:
    text = "編號 20260101 共 1234567 元，版本 1.2.3，時間 2026-01-01 10:20:30"
    assert RegexMasker(COMMON_PATTERNS).mask(text) == Masked(text, {})
