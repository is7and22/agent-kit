"""模型呼叫的護欄：送出前把個資換成代號、回來後檢查輸出並換回。

    guard = ModelGuard(masker=RegexMasker(COMMON_PATTERNS))
    roles = LlmRoles({"agent": LlmSpec(...)}, guard=guard)

`wrap()` 回傳的仍是原本那個類別的子類別，`bind_tools`、`with_structured_output`、`batch` 這些
都沿用原本的實作，最後一定走到 `_generate`、`_agenerate`、`_stream`、`_astream` 其中一個，護欄
就包在這四個上。三個容易漏的地方：

- 供應商套件可以另外提供原生事件串流（`_stream_chat_model_events`），不經過那四個，所以關掉它，
  讓 LangChain 退回用 `_stream` 轉
- 內層模型若拿得到 `run_manager`，會自己把還原前的 token 送給 callbacks，所以不傳給它
- OpenAI 的結構化輸出把解析好的物件放在 `additional_kwargs["parsed"]`，那裡也要還原

代號由原值用這個 `ModelGuard` 的隨機金鑰算出來，同一個值永遠是同一個代號，不必在節點之間傳
對照表。對照表每次呼叫新建，呼叫完就丟。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator, Mapping, Sequence
from functools import reduce
from itertools import count
from operator import add
from typing import Any, cast

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import BaseModel

from dev.contracts.model_guard import (
    GUARD_ATTR,
    MASKING,
    OUTPUT_CHECK,
    Masked,
    Masker,
    MaskingFailed,
    OutputCheck,
    OutputRejected,
    guard_parts,
)

#: 常見、靠格式就認得出來的幾類。人名、地址認不出來，要由項目加規則或換辨識服務
COMMON_PATTERNS: Mapping[str, str] = {
    "EMAIL": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",
    "ID_NUMBER": r"(?<![A-Za-z0-9])(?:[A-Z][1289]\d{8}|\d{17}[\dXx])(?![A-Za-z0-9])",
    "PHONE": r"(?<![A-Za-z0-9])(?:\+\d{1,3}[ -]?\d(?:[ -]?\d){6,11}|09\d{2}[ -]?\d{3}[ -]?\d{3}|1[3-9]\d{9})(?!\d)",
}

#: 回應 metadata 裡記「有問題但放行」的規則名
ISSUES_KEY = "output_issues"


def _unused_codes(text: str) -> Callable[[str], str]:
    """依序給代號，跳過原文裡剛好就有的字串：不跳過的話，還原時會把那幾個字也換成個資。"""
    numbers = count()
    return lambda kind: next(code for n in numbers if (code := f"<{kind}_{n}>") not in text)


class RegexMasker:
    """規則式遮罩器：`{類別: 正規表示式}`，寫在前面的先比對。類別用英文大寫，例 `PERSON`。"""

    def __init__(self, patterns: Mapping[str, str]) -> None:
        if not patterns:
            raise ValueError("RegexMasker 至少要一條規則")
        self._rules = [(kind, re.compile(pattern)) for kind, pattern in patterns.items()]
        empty = [kind for kind, rule in self._rules if rule.match("")]
        if empty:
            raise ValueError(f"這些規則連空字串都符合：{empty}")

    def mask(self, text: str) -> Masked:
        hits: list[tuple[int, int, str]] = []
        for kind, rule in self._rules:
            for m in rule.finditer(text):
                if all(m.end() <= start or m.start() >= end for start, end, _ in hits):
                    hits.append((m.start(), m.end(), kind))
        out, codes, at = [], {}, 0
        next_code = _unused_codes(text)
        for start, end, kind in sorted(hits):
            code = next_code(kind)
            codes[code] = text[start:end]
            out += [text[at:start], code]
            at = end
        return Masked("".join([*out, text[at:]]), codes)


class FakeMasker:
    """測試用：只遮指定的字串，`{原值: 類別}`。給了 `error` 就每次都丟它。"""

    def __init__(self, values: Mapping[str, str], *, error: Exception | None = None) -> None:
        self._values = dict(values)
        self._error = error

    def mask(self, text: str) -> Masked:
        if self._error is not None:
            raise self._error
        codes = {}
        next_code = _unused_codes(text)
        for value, kind in self._values.items():
            if value in text:
                code = next_code(kind)
                codes[code] = value
                text = text.replace(value, code)
        return Masked(text, codes)


# ── 走訪訊息內容 ─────────────────────────────────────────────────────

#: 內容區塊與工具呼叫最外層描述結構的鍵，值不是對話內容。更裡面同名的鍵是資料，照樣處理
_STRUCTURE_KEYS = frozenset({"type", "id", "index", "call_id", "tool_call_id", "mime_type", "media_type"})
#: 值是工具參數的鍵：底下每個值（含鍵名）都處理；值是字串時內容是 JSON
_ARGS_KEYS = frozenset({"args", "arguments", "input", "partial_json", "parsed"})
#: 帶檔案的區塊。只有這裡面的 base64 略過；用長相判斷的話，一長串號碼也像 base64
_MEDIA_TYPES = frozenset({
    "image", "image_url", "input_image", "audio", "input_audio", "video", "file", "input_file", "document", "media",
})
_DATA_URI = re.compile(r"data:[^,]{0,200};base64,[A-Za-z0-9+/=_\r\n-]*")
_BASE64 = re.compile(r"[A-Za-z0-9+/=_\r\n-]+")
_BASE64_KEYS = frozenset({"data", "base64", "file_data"})
#: 成對的 surrogate 是一個字，要一起解
_ESCAPED = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}")

Build = Callable[[Any], dict[str, Any]]
#: (文字, 位置, 把位置上的一小段包回訊息欄位, 是不是 JSON 的一段) → 新文字。位置是 None 表示文字是完整的
Visit = Callable[[str, "tuple[Any, ...] | None", Build, bool], str]


def _nowhere(_: Any) -> dict[str, Any]:
    return {}


def _walk_args(value: Any, visit: Visit) -> Any:
    """工具參數與解析好的物件：每個值都處理，含 dict 的鍵。數字也可能是電話或證號，遮到就變成字串。"""
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        text = str(value) if not isinstance(value, str) else value
        new = visit(text, None, _nowhere, False)
        return value if new == text else new
    if isinstance(value, Mapping):
        return {_walk_args(k, visit): _walk_args(v, visit) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return type(value)(_walk_args(v, visit) for v in value)
    if isinstance(value, BaseModel):
        # 不重新驗證：原值可能不符合 schema 對代號的限制，反過來也是
        return value.model_copy(update={
            name: _walk_args(getattr(value, name), visit) for name in type(value).model_fields})  # 動態取值：任意 schema
    return value


def _is_file_data(key: Any, value: Any, block: Mapping[Any, Any]) -> bool:
    if not isinstance(value, str):
        return False
    # 文件區塊的來源可以是純文字（`type` 是 `text`），那不是檔案內容
    return bool(_DATA_URI.fullmatch(value)) or (
        key in _BASE64_KEYS and block.get("type") != "text" and bool(_BASE64.fullmatch(value)))


def _walk(value: Any, visit: Visit, path: tuple[Any, ...], build: Build, as_json: bool,
          *, outer: bool = True, media: bool = False) -> Any:
    """訊息的 `content` 與 `additional_kwargs`。`outer` 是還在區塊最外層，`media` 是在帶檔案的區塊裡。"""
    if isinstance(value, str):
        return visit(value, path, build, as_json)
    if isinstance(value, (list, tuple)):
        return [
            _walk(v, visit, (*path, v.get("index", i) if isinstance(v, Mapping) else i),
                  lambda part: build([part]), as_json, outer=outer, media=media)
            for i, v in enumerate(value)
        ]
    if isinstance(value, Mapping):
        media = media or (outer and value.get("type") in _MEDIA_TYPES)
        frame = {k: value[k] for k in ("type", "index") if k in value}
        out = {}
        for key, v in value.items():
            def wrap(part: Any, key: Any = key) -> dict[str, Any]:
                return build({**frame, key: part})

            name = key if outer else _walk_args(key, visit)   # 最外層的鍵是格式，裡面的鍵是資料
            # 有的供應商串流到一半會從字串換成區塊，兩種寫法的正文算同一個位置
            here = ("content",) if outer and path[0] == "content" and key == "text" else (*path, key)
            if (outer and key in _STRUCTURE_KEYS) or "signature" in str(key) or key == "encrypted_content":
                out[name] = v
            elif media and _is_file_data(key, v, value):
                out[name] = v
            elif key in _ARGS_KEYS:
                out[name] = visit(v, here, wrap, True) if isinstance(v, str) else _walk_args(v, visit)
            elif isinstance(v, (int, float)):
                out[name] = _walk_args(v, visit)
            else:
                out[name] = _walk(v, visit, here, wrap, as_json, outer=False, media=media)
        return out
    return value


def _walk_kwargs(kwargs: Mapping[str, Any], visit: Visit, as_json: bool) -> dict[str, Any]:
    """`additional_kwargs`。`tool_calls` 這類清單裡的每一項，最外層的 id 不是對話內容。"""
    out = {}
    for key, v in kwargs.items():
        def wrap(part: Any, key: str = key) -> dict[str, Any]:
            return {"additional_kwargs": {key: part}}

        if "signature" in key:
            out[key] = v
        elif key in _ARGS_KEYS and not isinstance(v, str):
            out[key] = _walk_args(v, visit)
        else:
            out[key] = _walk(v, visit, ("kwargs", key), wrap, as_json)
    return out


def _rewrite(message: BaseMessage, visit: Visit, as_json: bool) -> dict[str, Any]:
    """一則訊息裡要換掉的欄位。"""
    update: dict[str, Any] = {
        "content": _walk(message.content, visit, ("content",), lambda x: {"content": x}, as_json),
        "additional_kwargs": _walk_kwargs(message.additional_kwargs, visit, as_json),
    }
    if message.name and not isinstance(message, ToolMessage):   # 工具訊息的 name 是工具名
        update["name"] = visit(message.name, None, _nowhere, False)
    if isinstance(message, AIMessage):
        update["tool_calls"] = [{**c, "args": _walk_args(c["args"], visit)} for c in message.tool_calls]
        update["invalid_tool_calls"] = [
            {**c, "args": visit(c["args"], None, _nowhere, True) if c["args"] else c["args"]}
            for c in message.invalid_tool_calls
        ]
    return update


# ── 一次模型呼叫 ─────────────────────────────────────────────────────


class _Call:
    """一次模型呼叫的對照表，與送出前、回來後各做什麼。"""

    def __init__(self, guard: ModelGuard, model: BaseChatModel, kwargs: Mapping[str, Any]) -> None:
        self._guard = guard
        self._codes: dict[str, str] = {}
        self._by_value: dict[str, str] = {}
        self._done: dict[str, str] = {}
        self._json_output = _wants_json(model, kwargs)

    # 送出前
    def mask_messages(self, messages: Sequence[BaseMessage]) -> list[BaseMessage]:
        return [m.model_copy(update=_rewrite(m, self._mask, False)) for m in messages]

    def mask_text(self, text: str) -> str:
        return self._mask(text, None, _nowhere, False)

    def _mask(self, text: str, path: tuple[Any, ...] | None, build: Build, as_json: bool) -> str:
        masker = self._guard.masker
        if masker is None or not text.strip():
            return text
        if text not in self._done:
            self._done[text] = self._mask_once(masker, text)
        return self._done[text]

    def _mask_once(self, masker: Masker, text: str) -> str:
        # JSON 裡的值可能帶跳脫（引號、換行、\uXXXX），遮罩器認不出來；整段一起遮，數字換成代號又會
        # 不是合法的 JSON。所以解開後逐個值遮
        if (data := _json_container(text)) is not None:
            masked = _walk_args(data, self._mask)
            return text if masked == data else json.dumps(masked, ensure_ascii=False)
        # 夾在一般文字裡的 JSON 片段解不開，至少把 \uXXXX 換回字
        text = _ESCAPED.sub(_unescape, text)
        try:
            found = masker.mask(text)
        except Exception as e:  # 遮罩器是項目注入的，什麼都可能丟；一律停下來，不送原文
            raise MaskingFailed(f"遮罩器 {type(masker).__name__} 失敗（{type(e).__name__}），模型沒有被呼叫") from e
        if not isinstance(found, Masked):
            raise MaskingFailed(f"遮罩器 {type(masker).__name__} 要回傳 Masked，收到 {type(found).__name__}，模型沒有被呼叫")
        if not found.codes:
            return found.text
        if not all(found.codes) or not all(found.codes.values()):
            raise MaskingFailed(f"遮罩器 {type(masker).__name__} 的對照表有空的代號或空的原值，模型沒有被呼叫")
        renamed = {theirs: self._code(theirs, value) for theirs, value in found.codes.items()}
        return _any_of(renamed).sub(lambda m: renamed[m.group()], found.text)

    def _code(self, theirs: str, value: str) -> str:
        # 辨識服務可能把同一個值一下標人名、一下標公司，代號照第一次的
        code = self._by_value.setdefault(value, self._guard.code(theirs, value))
        if self._codes.setdefault(code, value) != value:
            raise MaskingFailed("兩個不同的值算出同一個代號，模型沒有被呼叫")
        return code

    # 回來後
    def restore(self, text: str, as_json: bool) -> str:
        if not self._codes:
            return text

        def original(m: re.Match[str]) -> str:
            value = self._codes[m.group()]
            return json.dumps(value, ensure_ascii=False)[1:-1] if as_json else value

        return _any_of(self._codes).sub(original, text)

    def starts_code(self, tail: str) -> bool:
        return any(code.startswith(tail) and code != tail for code in self._codes)

    @property
    def masked_anything(self) -> bool:
        return bool(self._codes)

    @property
    def json_output(self) -> bool:
        return self._json_output

    def check(self, message: BaseMessage) -> list[str]:
        """跑輸出檢查。拒絕就丟 `OutputRejected`，其餘回傳要標記的規則名。"""
        issues = [check(cast(AIMessage, message)) for check in self._guard.output_checks]
        for issue in issues:
            if issue is not None and issue.reject:
                raise OutputRejected(issue.rule)
        return [issue.rule for issue in issues if issue is not None]

    def finish(self, result: ChatResult) -> ChatResult:
        """檢查、標記、還原一份完整的回應。"""
        flags = [self.check(g.message) for g in result.generations]
        done = []
        for generation, rules in zip(result.generations, flags, strict=True):
            message = generation.message.model_copy(update=_rewrite(
                generation.message, lambda text, path, build, as_json: self.restore(text, as_json), self._json_output))
            done.append(ChatGeneration(message=_flagged(message, rules), generation_info=generation.generation_info))
        return ChatResult(generations=done, llm_output=result.llm_output)

    def check_chunks(self, chunks: list[ChatGenerationChunk]) -> list[ChatGenerationChunk]:
        """串流收齊後檢查。標記放在最後一段。"""
        if not chunks:
            return chunks
        rules = self.check(reduce(add, chunks).message)
        chunks[-1].message = _flagged(chunks[-1].message, rules)
        return chunks


def _wants_json(model: BaseChatModel, kwargs: Mapping[str, Any]) -> bool:
    """這次呼叫模型回的文字是不是 JSON。設定可能在呼叫參數、模型的欄位或 `model_kwargs`。"""
    extra = getattr(model, "model_kwargs", None) or {}  # 動態取值：只有部分供應商有

    def setting(name: str) -> Any:
        return kwargs.get(name) or extra.get(name) or getattr(model, name, None)  # 動態取值：各供應商欄位不同

    shape = setting("response_format")
    if isinstance(shape, Mapping):
        shape = shape.get("type") != "text"
    return bool(shape or setting("response_schema") or setting("response_json_schema") or setting("format")
                or setting("response_mime_type") == "application/json")


def _json_container(text: str) -> dict[str, Any] | list[Any] | None:
    """整段是 JSON 的物件或陣列就回解析結果，不是回 `None`。"""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, (dict, list)) else None


def _unescape(m: re.Match[str]) -> str:
    char: str = json.loads(f'"{m.group()}"')
    # ASCII 可能是跳脫過的引號，落單的 surrogate 不是合法字元，都留著
    return m.group() if char < "\x80" or "\ud800" <= char <= "\udfff" else char


def _any_of(codes: Mapping[str, str]) -> re.Pattern[str]:
    return re.compile("|".join(re.escape(c) for c in sorted(codes, key=len, reverse=True)))


def _flagged(message: BaseMessage, rules: Sequence[str]) -> Any:
    if not rules:
        return message
    return message.model_copy(update={"response_metadata": {**message.response_metadata, ISSUES_KEY: list(rules)}})


class _StreamRestorer:
    """逐段還原。代號可能被切在兩段之間，結尾像代號開頭的那幾個字先留著，跟下一段接起來再判斷。"""

    def __init__(self, call: _Call) -> None:
        self._call = call
        self._held: dict[tuple[Any, ...], tuple[str, Build]] = {}
        self._last_id: str | None = None

    def _visit(self, text: str, path: tuple[Any, ...] | None, build: Build, as_json: bool) -> str:
        if path is None:
            return self._call.restore(text, as_json)
        text = self._held.pop(path, ("", build))[0] + text
        cut = text.rfind("[")
        if cut >= 0 and self._call.starts_code(text[cut:]):
            self._held[path] = (text[cut:], build)
            text = text[:cut]
        return self._call.restore(text, as_json)

    def push(self, chunk: ChatGenerationChunk) -> list[ChatGenerationChunk]:
        if not self._call.masked_anything:
            return [chunk]
        message = chunk.message
        self._last_id = message.id or self._last_id
        update = _rewrite(message, self._visit, self._call.json_output)
        if isinstance(message, AIMessageChunk) and message.tool_call_chunks:
            update["tool_call_chunks"] = [self._tool_chunk(c) for c in message.tool_call_chunks]
            # tool_calls 由 tool_call_chunks 推，要重新建構才會跟著換
            update["tool_calls"], update["invalid_tool_calls"] = [], []
            kept = {name: getattr(message, name) for name in type(message).model_fields}  # 動態取值：逐欄照抄
            message = type(message)(**{**kept, **update})
        else:
            message = message.model_copy(update=update)
        last = isinstance(message, AIMessageChunk) and message.chunk_position == "last"
        tail = self.flush() if last else []
        if tail and isinstance(message, AIMessageChunk):
            # 標成最後一段的要真的在最後，LangChain 看到它才把工具參數收尾
            message = message.model_copy(update={"chunk_position": None})
            tail[-1].message = tail[-1].message.model_copy(update={"chunk_position": "last"})
        return [ChatGenerationChunk(message=message, generation_info=chunk.generation_info), *tail]

    def _tool_chunk(self, c: Any) -> dict[str, Any]:
        index = c["index"]

        def build(part: Any) -> dict[str, Any]:
            return {"tool_call_chunks": [
                {"name": None, "args": part, "id": None, "index": index, "type": "tool_call_chunk"}]}

        # 沒有 index 的段不會跟別段合併，本身就是完整的
        path = None if index is None else ("tool", index)
        return {**c, "args": self._visit(c["args"], path, build, True) if c["args"] else c["args"]}

    def flush(self) -> list[ChatGenerationChunk]:
        """結束時還留著的字：不是代號，照原樣交出去。"""
        held, self._held = list(self._held.values()), {}
        return [ChatGenerationChunk(message=AIMessageChunk(**{"content": "", "id": self._last_id, **build(text)}))
                for text, build in held]


# ── 包在模型類別上的四個方法 ────────────────────────────────────────


class _Guarded:
    """混進模型類別的那一層。`_guard`、`_unguarded_class` 由 `ModelGuard.wrap` 放在類別上：放類別不放
    實例，`model_copy`、`configurable_fields` 這類重新造實例的做法才不會把護欄弄丟。"""

    _guard: ModelGuard
    _unguarded_class: type[BaseChatModel]

    def _inner(self) -> BaseChatModel:
        """同一份狀態、沒有護欄的模型。每次現做，改了欄位（例：`temperature`）才會生效。"""
        inner = object.__new__(self._unguarded_class)
        for slot in ("__dict__", "__pydantic_fields_set__", "__pydantic_extra__", "__pydantic_private__"):
            object.__setattr__(inner, slot, getattr(self, slot))  # 動態取值：pydantic 實例的全部狀態就這四個
        return inner

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None,
                  run_manager: CallbackManagerForLLMRun | None = None, **kwargs: Any) -> ChatResult:
        call = _Call(self._guard, self._inner(), kwargs)
        return call.finish(self._inner()._generate(call.mask_messages(messages), stop=stop, **kwargs))

    async def _agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None,
                         run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any) -> ChatResult:
        call = _Call(self._guard, self._inner(), kwargs)
        masked = await asyncio.to_thread(call.mask_messages, messages)
        return await asyncio.to_thread(call.finish, await self._inner()._agenerate(masked, stop=stop, **kwargs))

    def _get_llm_string(self, stop: list[str] | None = None, **kwargs: Any) -> str:
        # LangChain 的快取鍵。不分開的話，沒帶護欄的同型模型存過的回應會跳過輸出檢查
        return f"{self._inner()._get_llm_string(stop=stop, **kwargs)}|{self._guard.code('GUARD', '')}"

    # 有的供應商數 token 也是把內容送出去
    def get_num_tokens(self, text: str) -> int:
        return self._inner().get_num_tokens(_Call(self._guard, self._inner(), {}).mask_text(text))

    def get_num_tokens_from_messages(self, messages: list[BaseMessage], tools: Sequence[Any] | None = None,
                                     **kwargs: Any) -> int:
        masked = _Call(self._guard, self._inner(), {}).mask_messages(messages)
        return self._inner().get_num_tokens_from_messages(masked, tools, **kwargs)


class _GuardedStream:
    """模型自己有 `_stream` 才混進來：LangChain 看有沒有覆寫決定要不要走串流。"""

    def _stream(self: Any, messages: list[BaseMessage], stop: list[str] | None = None,
                run_manager: CallbackManagerForLLMRun | None = None, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        call = _Call(self._guard, self._inner(), kwargs)
        out = _StreamRestorer(call)
        masked = call.mask_messages(messages)
        source = self._inner()._stream(masked, stop=stop, **kwargs)
        try:
            chunks = call.check_chunks(list(source)) if self._guard.output_checks else source
            for chunk in _each(chunks, out):
                if run_manager is not None:
                    run_manager.on_llm_new_token(chunk.message.content, chunk=chunk)
                yield chunk
        finally:
            if isinstance(source, Generator):   # 介面只要求 iterator，不一定關得了
                source.close()


class _GuardedAStream:
    """模型自己有 `_astream` 才混進來。沒有的話 LangChain 會在執行緒裡走上面的 `_stream`。"""

    async def _astream(self: Any, messages: list[BaseMessage], stop: list[str] | None = None,
                       run_manager: AsyncCallbackManagerForLLMRun | None = None,
                       **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        call = _Call(self._guard, self._inner(), kwargs)
        out = _StreamRestorer(call)
        masked = await asyncio.to_thread(call.mask_messages, messages)
        source = chunks = self._inner()._astream(masked, stop=stop, **kwargs)
        try:
            if self._guard.output_checks:
                collected = [chunk async for chunk in source]
                chunks = _aiter(await asyncio.to_thread(call.check_chunks, collected))
            async for chunk in _aeach(chunks, out):
                if run_manager is not None:
                    await run_manager.on_llm_new_token(chunk.message.content, chunk=chunk)
                yield chunk
        finally:
            if isinstance(source, AsyncGenerator):   # 介面只要求 iterator，不一定關得了
                await source.aclose()


def _each(source: Any, out: _StreamRestorer) -> Iterator[ChatGenerationChunk]:
    for chunk in source:
        yield from out.push(chunk)
    yield from out.flush()


async def _aeach(source: AsyncIterator[ChatGenerationChunk], out: _StreamRestorer) -> AsyncIterator[ChatGenerationChunk]:
    async for chunk in source:
        for done in out.push(chunk):
            yield done
    for done in out.flush():
        yield done


async def _aiter(chunks: list[ChatGenerationChunk]) -> AsyncIterator[ChatGenerationChunk]:
    for chunk in chunks:
        yield chunk


class ModelGuard:
    """遮罩器與輸出檢查，包到模型物件上。至少要給一樣。

    `output_checks` 有東西時，串流會先收齊、檢查過才交給節點，使用者看到的不再是逐字出現。
    """

    def __init__(self, masker: Masker | None = None, output_checks: Sequence[OutputCheck] = ()) -> None:
        if masker is None and not output_checks:
            raise ValueError("ModelGuard 至少要給 masker 或 output_checks")
        self.masker = masker
        self.output_checks = tuple(output_checks)
        #: 掛了哪幾樣，graphdoc 讀它
        self.parts = ((MASKING,) if masker is not None else ()) + ((OUTPUT_CHECK,) if output_checks else ())
        self._key = secrets.token_bytes(32)
        self._classes: dict[type[BaseChatModel], type[BaseChatModel]] = {}

    def code(self, theirs: str, value: str) -> str:
        """`value` 的代號，例 `[PERSON_1A2B3C4D]`。類別取自遮罩器給的代號 `theirs`。"""
        kind = re.search(r"[A-Za-z]+(?:_[A-Za-z]+)*", theirs)
        digest = hmac.new(self._key, value.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()[:8]
        return f"[{kind.group().upper() if kind else 'PII'}_{digest.upper()}]"

    def wrap(self, llm: BaseChatModel) -> BaseChatModel:
        """回傳帶護欄的同一種模型，`llm` 本身不變。要在 `bind_tools` 之前包。"""
        if not isinstance(llm, BaseChatModel):
            raise TypeError(f"只能包 chat model，收到 {type(llm).__name__}；綁工具、結構化輸出要在包好之後做")
        if guard_parts(llm):
            raise ValueError("這個模型物件已經帶護欄了")
        guarded = object.__new__(self._class_for(type(llm)))
        for slot, value in {
            "__dict__": dict(llm.__dict__),
            "__pydantic_fields_set__": set(llm.model_fields_set),
            "__pydantic_extra__": llm.__pydantic_extra__,
            "__pydantic_private__": llm.__pydantic_private__,
        }.items():
            object.__setattr__(guarded, slot, value)
        return guarded

    def _class_for(self, cls: type[BaseChatModel]) -> type[BaseChatModel]:
        if cls in self._classes:
            return self._classes[cls]
        mixins: list[type] = [_Guarded]
        if cls._stream is not BaseChatModel._stream:
            mixins.append(_GuardedStream)
        if cls._astream is not BaseChatModel._astream:
            mixins.append(_GuardedAStream)
        # 名稱照原本的：LangChain 用類別名認供應商，追蹤也顯示它
        metaclass: Any = type(cls)
        new = cast("type[BaseChatModel]", metaclass(cls.__name__, (*mixins, cls), {
            "__module__": cls.__module__, "__qualname__": cls.__qualname__, "__doc__": cls.__doc__}))
        for name, value in {
            "_guard": self, "_unguarded_class": cls, GUARD_ATTR: self.parts,
            "_stream_chat_model_events": None, "_astream_chat_model_events": None,
        }.items():
            setattr(new, name, value)  # 動態設值：建好類別之後才放，pydantic 不會把它們當欄位
        return self._classes.setdefault(cls, new)
