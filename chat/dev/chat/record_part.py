"""agent 交給紀錄的那一部分：核心不知道、只有 agent 跑過才知道的欄位。

每一輪的回答由核心寫一筆（`dev.chat.core`，舊接法是 `dev.chat.record.record_turns`）。核心那一部分
是入口、身分、耗時、token、outcome、trace id、manifest 版本、回答文字；有些欄位只有 agent 知道，
由 agent 在跑的過程中交出來，核心在整輪結束時合併、寫一次。agent 不直接寫資料庫。

    from dev.chat.record_part import submit_record_part

    async def mask(state):
        masked = redact(state["messages"][-1].content)
        submit_record_part(question=masked)          # 存遮蔽後的問題
        ...

    async def gate(state):
        if blocked(state):
            submit_record_part(record=False)         # 這一輪不留紀錄
        submit_record_part(role=decided_role(state)) # 跑到這裡才知道的角色

    async def clarify(state):
        submit_record_part(answer=CARD_TEXT)         # 以 interrupt 結束的一輪：回答是卡片上那句話
        submit_record_part(clarify={"asked": CARD_TEXT, "candidates": names})
        interrupt({"type": "ask", "text": CARD_TEXT})

    async def search(state):
        rows = await find(state)
        submit_record_part(evidence=[{"source": f"row:{r.id}", "label": r.title} for r in rows])

| 參數 | 不交時用 |
|---|---|
| `question` | 請求原文（續答是決定的 JSON） |
| `answer` | 核心從 text 事件收的文字（以 interrupt 結束的一輪通常是空字串） |
| `tool_calls` | 核心從工具事件收的 `{name, status}` |
| `role` | 已驗身分的角色（`role_of`） |
| `record=False` | 照常寫 |
| `evidence` | 不寫（`NULL`） |
| `clarify` | 不寫（`NULL`） |
| `detail` | 不寫（`NULL`） |

`evidence` 是這一輪回答依據的清單，每項 `{source, label, url?, excerpt?, version?, readAt?, check?}`：`source`
是 agent 自訂、可穩定比對的識別（例 `row:123`），`label` 給人看，`url`、`excerpt` 可選。`version` 是讀到
的那一版 `{kind, value}`，`kind` 是 `commit`（40 字 hex 的 git sha）、`updated_at`（來源自己的更新時間，
ISO 8601 帶時區）或 `content_hash`（`sha256:` 加 64 字 hex）；`readAt` 是讀到的時間（ISO 8601 帶時區）。
兩者可選，照交的原樣存。`check` 是引用查核的結果 `{found, reason?, action?}`，由
`dev.chat.citation.CitationGate` 寫。有 git 的來源，`url` 由 agent 寫成指向那個 commit 的連結，核心不組。`clarify` 是這一輪在追問時
的 `{asked, candidates}`（問了什麼、候選清單，候選可空），沒有追問就不交。`detail` 是 agent 自己的結構化
結果，一個 JSON object：格式由 agent 自訂，kit 只驗存得進去，不解讀內容。交了不只一次時整份以最後一次
為準，不逐鍵合併。

## 規則

- 可以分幾次交、在不同節點交。同一欄位交了不只一次，以最後一次為準；沒交的欄位不動
- 例外是 `evidence`：每次交的接在前面交的後面，照交出順序，不互相蓋掉（兩個節點各查一部分依據）
- 合併時 agent 交的蓋過核心的。`tool_calls` 交了就整份取代核心收的，不逐筆合併
- 核心在整輪跑完（終結事件、例外、取消）才讀，所以最後一個節點交的也算得到。中途失敗或取消
  的那一輪照常寫一筆失敗紀錄，帶上失敗前已經交的部分
- 以 interrupt 結束的一輪也在那時寫：在 `interrupt()` 前交的 `answer` 進中斷那一筆。暫存一輪一個，
  續答那一輪交的只進續答那一筆，蓋不到中斷那一筆
- 交了 `record=False` 的那一輪一筆都不寫（失敗紀錄也不寫），也不記 error log
- 沒有接紀錄時呼叫不會出錯，交的東西直接丟掉（記 debug log）
- 核心與 `record_turns` 都接時，核心只拆得掉直接包在外面的那一層 `record_turns`。中間又包了別的
  wrapper 時拆不掉，會寫兩筆，而且 agent 交的部分只進 `record_turns` 那一筆；這時記一行 warning

## 為什麼用 contextvars

跟 `emit_flywheel_signal` 同一套：核心在一輪開始時開一個暫存，LangGraph 節點在複製出來的
context 裡跑，拿到同一個暫存物件，append 進去的東西核心看得到。比起其他做法：

- graph 的 state 欄位：要每個項目的 state 都加同名欄位，而且核心要多讀一次 checkpoint；
  自己實作 `ChatAgent` 的沒有 graph state 可讀
- 一個 `CUSTOM` 事件：事件會照原樣送到前端，遮蔽前後的問題、引用明細都不該出去
- 給 `RecordingConfig` 一個回呼：回呼只拿得到請求與身分，拿不到節點跑出來的東西；三個入口
  的設定也不同（MCP 沒有 `RecordingConfig`）

三個入口都經 `run_turn`，暫存在那裡開，所以走的是同一條路。
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from loguru import logger


@dataclass(frozen=True)
class RecordPart:
    """agent 交出的那一部分。`None` 代表沒交，用核心的值。"""

    question: str | None = None
    answer: str | None = None
    tool_calls: tuple[dict[str, Any], ...] | None = None
    role: str | None = None
    record: bool | None = None
    evidence: tuple[dict[str, Any], ...] | None = None
    clarify: dict[str, Any] | None = None
    detail: dict[str, Any] | None = None

    def merged(self, later: RecordPart) -> RecordPart:
        """`later` 有交的欄位蓋過這一份；`evidence` 接在後面。"""
        changes = {name: value for name, value in vars(later).items() if value is not None}
        if later.evidence is not None and self.evidence is not None:
            changes["evidence"] = self.evidence + later.evidence
        return replace(self, **changes)

    @property
    def skipped(self) -> bool:
        return self.record is False


class RecordPartBucket:
    """一輪的暫存。核心用 `part` 讀合併後的結果。"""

    def __init__(self) -> None:
        self.part = RecordPart()
        # 同步節點在執行緒池裡跑，同一步的兩個節點可能同時交：先讀後寫要上鎖
        self._lock = threading.Lock()

    def add(self, part: RecordPart) -> None:
        with self._lock:
            self.part = self.part.merged(part)


_BUCKET: ContextVar[RecordPartBucket | None] = ContextVar("dev_chat_record_part", default=None)


def submit_record_part(
    *,
    question: str | None = None,
    answer: str | None = None,
    tool_calls: Sequence[Mapping[str, Any]] | None = None,
    role: str | None = None,
    record: bool | None = None,
    evidence: Sequence[Mapping[str, Any]] | None = None,
    clarify: Mapping[str, Any] | None = None,
    detail: Mapping[str, Any] | None = None,
) -> None:
    """交出這一輪紀錄裡 agent 那一部分。見模組 docstring。

    值不合法時丟 `TypeError`、`ValueError`（寫錯的是節點，要在開發時就紅）：`tool_calls` 每一筆
    要是可轉 JSON 的 dict，`role` 不得是空字串；`evidence` 每一項要有非空字串的 `source`、`label`
    （訊息指出第幾項），`version`、`readAt` 有交就要合格式，`clarify` 要有非空字串的 `asked`。兩者
    都不收規定以外的鍵。`detail` 要是可轉 JSON 的 dict，不驗裡面有哪些鍵。
    """
    if question is not None and not isinstance(question, str):
        raise TypeError(f"question 要是字串：{type(question).__name__}")
    if answer is not None and not isinstance(answer, str):
        raise TypeError(f"answer 要是字串：{type(answer).__name__}")
    if role is not None and (not isinstance(role, str) or not role):
        raise ValueError(f"role 要是非空字串：{role!r}")
    if record is not None and not isinstance(record, bool):
        raise TypeError(f"record 要是 bool：{type(record).__name__}")
    calls: tuple[dict[str, Any], ...] | None = None
    if tool_calls is not None:
        if isinstance(tool_calls, (str, bytes, Mapping)):
            raise TypeError("tool_calls 要是 dict 的序列")
        calls = tuple(_tool_call(c) for c in tool_calls)
    items = None if evidence is None else _evidence(evidence)
    asking = None if clarify is None else _clarify(clarify)
    own = None if detail is None else _detail(detail)
    bucket = _BUCKET.get()
    if bucket is None:
        logger.debug("[record] 沒有接紀錄，agent 交的紀錄部分丟掉")
        return
    bucket.add(
        RecordPart(
            question=question,
            answer=answer,
            tool_calls=calls,
            role=role,
            record=record,
            evidence=items,
            clarify=asking,
            detail=own,
        )
    )


def _tool_call(call: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(call, Mapping):
        raise TypeError(f"tool_calls 的每一筆要是 dict：{type(call).__name__}")
    try:
        # 走一次 JSON 來回：驗證之外也做深拷貝，節點交出後再改自己的 list，紀錄不跟著變
        out: dict[str, Any] = json.loads(json.dumps(dict(call)))
    except (TypeError, ValueError) as e:
        raise TypeError(f"tool_calls 的每一筆要能轉成 JSON：{e}") from e
    return out


_EVIDENCE_KEYS = frozenset({"source", "label", "url", "excerpt", "version", "readAt", "check"})
_CHECK_KEYS = frozenset({"found", "reason", "action"})
_VERSION_KEYS = frozenset({"kind", "value"})
_COMMIT = re.compile(r"[0-9a-fA-F]{40}")
_CONTENT_HASH = re.compile(r"sha256:[0-9a-fA-F]{64}")
_CLARIFY_KEYS = frozenset({"asked", "candidates"})


def _evidence(evidence: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    if isinstance(evidence, (str, bytes, Mapping)):
        raise TypeError("evidence 要是 dict 的序列")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(evidence, start=1):
        where = f"evidence 第 {i} 項"
        if not isinstance(item, Mapping):
            raise TypeError(f"{where}要是 dict：{type(item).__name__}")
        extra = set(item) - _EVIDENCE_KEYS
        if extra:
            raise ValueError(
                f"{where}有認不得的鍵 {sorted(map(str, extra))}，只收 source、label、url、excerpt、version、readAt、check"
            )
        for key in ("source", "label"):
            value = item.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{where}缺 {key}（要是非空字串）：{value!r}")
        for key in ("url", "excerpt"):
            if item.get(key) is not None and not isinstance(item[key], str):
                raise TypeError(f"{where}的 {key} 要是字串：{type(item[key]).__name__}")
        cleaned = {k: v for k, v in item.items() if v is not None}
        if "version" in cleaned:
            cleaned["version"] = _version(cleaned["version"], where)
        if "readAt" in cleaned:
            _aware_time(cleaned["readAt"], f"{where}的 readAt")
        if "check" in cleaned:
            cleaned["check"] = _check(cleaned["check"], where)
        _no_nul(cleaned, where)
        out.append(cleaned)
    return tuple(out)


def _check(check: Any, where: str) -> dict[str, Any]:
    if not isinstance(check, Mapping):
        raise TypeError(f"{where}的 check 要是 dict：{type(check).__name__}")
    extra = set(check) - _CHECK_KEYS
    if extra:
        raise ValueError(f"{where}的 check 有認不得的鍵 {sorted(map(str, extra))}，只收 found、reason、action")
    if not isinstance(check.get("found"), bool):
        raise TypeError(f"{where}的 check 缺 found（要是 bool）：{check.get('found')!r}")
    for key in ("reason", "action"):
        if check.get(key) is not None and not isinstance(check[key], str):
            raise TypeError(f"{where}的 check.{key} 要是字串：{type(check[key]).__name__}")
    if not check["found"] and not check.get("reason"):
        raise ValueError(f"{where}的 check 是找不到，要寫 reason")
    return {k: v for k, v in check.items() if v is not None}


def _version(version: Any, where: str) -> dict[str, str]:
    if not isinstance(version, Mapping):
        raise TypeError(f"{where}的 version 要是 dict：{type(version).__name__}")
    extra = set(version) - _VERSION_KEYS
    if extra:
        raise ValueError(f"{where}的 version 有認不得的鍵 {sorted(map(str, extra))}，只收 kind、value")
    kind, value = version.get("kind"), version.get("value")
    if not isinstance(value, str):
        raise ValueError(f"{where}的 version 缺 value（要是字串）：{value!r}")
    if kind == "commit":
        if not _COMMIT.fullmatch(value):
            raise ValueError(f"{where}的 version 是 commit，value 要是 40 字 hex 的 sha：{value!r}")
    elif kind == "updated_at":
        _aware_time(value, f"{where}的 version（updated_at）")
    elif kind == "content_hash":
        if not _CONTENT_HASH.fullmatch(value):
            raise ValueError(f"{where}的 version 是 content_hash，value 要形如 sha256:<64 字 hex>：{value!r}")
    else:
        raise ValueError(f"{where}的 version.kind 只能是 commit、updated_at、content_hash：{kind!r}")
    return {"kind": kind, "value": value}


def _aware_time(value: Any, where: str) -> None:
    """ISO 8601 且帶時區。沒時區的時間各地讀法不同，事後比不出先後。"""
    if not isinstance(value, str):
        raise TypeError(f"{where}要是 ISO 8601 字串：{type(value).__name__}")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"{where}不是 ISO 8601 時間：{value!r}") from e
    if parsed.tzinfo is None:
        raise ValueError(f"{where}要帶時區：{value!r}")


def _clarify(clarify: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(clarify, Mapping):
        raise TypeError(f"clarify 要是 dict：{type(clarify).__name__}")
    extra = set(clarify) - _CLARIFY_KEYS
    if extra:
        raise ValueError(f"clarify 有認不得的鍵 {sorted(map(str, extra))}，只收 asked、candidates")
    asked = clarify.get("asked")
    if not isinstance(asked, str) or not asked:
        raise ValueError(f"clarify 缺 asked（要是非空字串）：{asked!r}")
    candidates = clarify.get("candidates")
    if candidates is None:
        candidates = []
    elif isinstance(candidates, (str, bytes, Mapping)) or not isinstance(candidates, Sequence):
        raise TypeError("clarify 的 candidates 要是序列")
    try:
        # 同 tool_calls：驗證可轉 JSON，順便深拷貝
        out: dict[str, Any] = json.loads(json.dumps({"asked": asked, "candidates": list(candidates)}))
    except (TypeError, ValueError) as e:
        raise TypeError(f"clarify 的 candidates 要能轉成 JSON：{e}") from e
    _no_nul(out, "clarify ")
    return out


def _detail(detail: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(detail, Mapping):
        raise TypeError(f"detail 要是 dict：{type(detail).__name__}")
    try:
        # 內容沒有固定形狀，jsonb 不收的值（NaN、Infinity、落單的 surrogate）也要在這裡擋：
        # 寫入時才失敗的話，丟的是整筆紀錄
        text = json.dumps(dict(detail), allow_nan=False, ensure_ascii=False)
        text.encode("utf-8")
    except TypeError as e:
        raise TypeError(f"detail 要能轉成 JSON：{e}") from e
    except ValueError as e:
        raise ValueError(f"detail 要能轉成 JSON：{e}") from e
    # 來回一次順便深拷貝，節點交出後再改自己的 dict，紀錄不跟著變
    out: dict[str, Any] = json.loads(text)
    _no_nul(out, "detail ")
    return out


def _no_nul(value: Any, where: str) -> None:
    """Postgres 的 jsonb 不收 NUL 字元，整筆紀錄會寫不進去；交出時就擋下。"""
    if _has_nul(value):
        raise ValueError(f"{where}含 NUL 字元（\\x00），紀錄寫不進去；請在交出前拿掉")


def _has_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, Mapping):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_nul(v) for v in value)
    return False


@contextmanager
def collect_record_part() -> Iterator[RecordPartBucket]:
    """開一輪的暫存。給核心與 `record_turns` 用；項目不必直接呼叫。"""
    if _BUCKET.get() is not None:
        # 例：record_turns 包過的 agent 外面又包了一層，核心拆不掉。內層的暫存會遮住外層，
        # 節點交的東西只進內層，外層那筆會寫成核心的值（例：問題原文）
        logger.warning("[record] 這一輪已經開了紀錄暫存，又開一個：agent 交的部分只進內層那一個")
    bucket = RecordPartBucket()
    token = _BUCKET.set(bucket)
    try:
        yield bucket
    finally:
        try:
            _BUCKET.reset(token)
        except ValueError:  # 跨 context 收尾（async generator 被別的 task 關掉）時 reset 不了
            _BUCKET.set(None)


__all__ = ["RecordPart", "RecordPartBucket", "collect_record_part", "submit_record_part"]
