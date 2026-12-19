"""引用查核：回答附的每一條依據，都要在這次執行實際取到的來源裡找得到。

    檢索或讀取 → 來源 → 模型回答附依據 → CitationGate → 交出／不交出 → 紀錄

`CitationGate` 是放在「交出回答」之前的節點。項目繼承它，說明依據與來源從 state 的哪裡來、
交出與不交出時各做什麼；kit 負責逐條查核、照設定的處置選一條路、把結果寫進紀錄。

    class CheckCitations(CitationGate):
        async def cited(self, state):
            return CitedAnswer(citations=state["citations"], sources=state["sources"])

        async def deliver(self, state, report):
            return {"messages": [AIMessage(content=state["draft"])]}

        async def withhold(self, state, report):
            return {"messages": [AIMessage(content="找不到可靠的依據，這題先不回答。")]}

        @text_reply_node          # 這個節點自己把文字送給使用者時才要；漏了使用者收不到字
        async def __call__(self, state):
            return await super().__call__(state)

    builder.add_node("check_citations", CheckCitations(on_missing=CitationAction.BLOCK))

## 來源只放這次執行取到的

`sources` 給的是模型這次真的讀到的文字，不是整個資料庫，也不是上一輪留在 state 裡的。範圍放大的話，
模型引了它沒讀過的東西也會查得到，而且不會有任何訊息。kit 看不出範圍對不對，由項目保證。

## 預設的比對

`ExactCitationChecker` 先用 `source` 找來源，再看 `excerpt` 有沒有逐字出現在那份來源的內容裡（空白與全半形
的差異不計）。編號對而內容不對、沒附 `excerpt`，都是找不到。要語意比對就注入自己的 `CitationChecker`。

查核器丟例外時不接：這一輪失敗，回答不會交出去。
"""

from __future__ import annotations

import re
from abc import abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from loguru import logger

from dev.chat.record_part import submit_record_part
from dev.contracts.node_base import NodeBase


@dataclass(frozen=True)
class Citation:
    """回答附的一條依據。欄位同紀錄的 `evidence`；`excerpt` 是回答宣稱來源寫了的那段文字。"""

    source: str
    label: str = ""
    excerpt: str | None = None
    url: str | None = None
    version: Mapping[str, str] | None = None
    read_at: str | None = None


@dataclass(frozen=True)
class Source:
    """這次執行取到的一份來源。同一個 `id` 可以有好幾份（例：同一份文件的幾個段落）。"""

    id: str
    text: str


@dataclass(frozen=True)
class CitedAnswer:
    citations: Sequence[Citation]
    sources: Sequence[Source]


@dataclass(frozen=True)
class CitationResult:
    """一條依據的查核結果。找不到時 `reason` 必填。"""

    citation: Citation
    found: bool
    reason: str | None = None

    def __post_init__(self) -> None:
        if not self.found and not (self.reason and self.reason.strip()):
            raise ValueError("找不到的依據要寫 reason")


class CitationAction(str, Enum):
    """有依據找不到時怎麼處置。kit 沒有預設，由項目選。"""

    BLOCK = "block"
    MARK = "mark"
    REWRITE = "rewrite"


@dataclass(frozen=True)
class CitationReport:
    """`results` 與依據同順序；`action` 是這次採用的處置，`None` 是沒有問題、照常交出。"""

    results: tuple[CitationResult, ...]
    action: CitationAction | None = None

    @property
    def missing(self) -> tuple[CitationResult, ...]:
        return tuple(r for r in self.results if not r.found)


class CitationChecker(Protocol):
    """查核器：每條依據回一筆結果，順序與 `citations` 相同，不得少。"""

    async def check(self, citations: Sequence[Citation], sources: Sequence[Source]) -> Sequence[CitationResult]: ...


# 全形的 ASCII（！到～）與全形空白。不用 NFKC：它會把 10² 變成 102，內容不同也算相同
_HALF_WIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)} | {0x3000: 0x20}
# 半形數字之間的全形逗號、句點是句讀，不是千分位或小數點：補一格空白，跟 `1,234` 分得開
_WIDE_PAUSE = re.compile(r"(?<=[0-9])([，．])(?=[0-9])")
_SPACE = re.compile(r"\s+")
_WORD_END = re.compile(r"[0-9A-Za-z]")
_NUMBER_PAUSE = re.compile(r"[0-9][.,]")


def normalize(text: str) -> str:
    """全形英數與標點轉半形、去空白。

    兩種空白留一格，拿掉會變成別的內容：英數字之間（`1 2` 不是 `12`），數字後的逗號、句點與下一個
    數字之間（`15, 20` 是兩個數，`1,234` 是一個）。
    """
    half = _WIDE_PAUSE.sub(r"\1 ", text).translate(_HALF_WIDTH).strip()

    def gap(m: re.Match[str]) -> str:
        before, after = half[max(0, m.start() - 2):m.start()], half[m.end()]   # strip 過，空白後面一定有字
        words = _WORD_END.fullmatch(before[-1]) and _WORD_END.fullmatch(after)
        pause = _NUMBER_PAUSE.fullmatch(before) and after in "0123456789"
        return " " if words or pause else ""

    return _SPACE.sub(gap, half)


def _contains(text: str, excerpt: str) -> bool:
    """`excerpt` 逐字出現在 `text`，而且沒有把數字切斷：`5件` 不算出現在 `15件` 裡。兩者都正規化過。"""
    # 摘錄自己中間的 `15,20` 與 `15, 20` 只差空白或全半形，算相同
    pattern = re.sub(r"(?<=[0-9])(,|\\\.)(?:\\ )?(?=[0-9])", r"\1 ?", re.escape(excerpt))
    if excerpt[0] in "0123456789":
        pattern = r"(?<![0-9])(?<![0-9][.,])" + pattern
    if excerpt[-1] in "0123456789":
        pattern += r"(?![0-9])(?![.,][0-9])"
    elif _NUMBER_PAUSE.fullmatch(excerpt[-2:]):
        pattern += r"(?![0-9])"
    return re.search(pattern, text) is not None


class ExactCitationChecker:
    """預設查核器：同一個 `source` 的來源裡，要逐字找得到 `excerpt`（見 `normalize`）。"""

    async def check(self, citations: Sequence[Citation], sources: Sequence[Source]) -> tuple[CitationResult, ...]:
        texts: dict[str, list[str]] = {}
        for source in sources:
            texts.setdefault(source.id, []).append(normalize(source.text))
        return tuple(self._one(c, texts.get(c.source)) for c in citations)

    @staticmethod
    def _one(citation: Citation, texts: list[str] | None) -> CitationResult:
        if texts is None:
            return CitationResult(citation, False, "這次執行沒有取到這個來源")
        excerpt = normalize(citation.excerpt or "")
        if not excerpt:
            return CitationResult(citation, False, "沒有附摘錄，無法比對內容")
        if not any(_contains(text, excerpt) for text in texts):
            return CitationResult(citation, False, "來源裡沒有這段內容")
        return CitationResult(citation, True)


#: 固定一種處置，或看 state 與結果決定（例：第一次重寫，再不過就擋下）。state 的型別由項目的圖決定
CitationPolicy = CitationAction | Callable[[Any, tuple[CitationResult, ...]], CitationAction]


def _is_policy(value: object) -> bool:
    return isinstance(value, CitationAction) or callable(value)


class CitationGate(NodeBase):
    """交出回答前的查核節點，見模組 docstring。

    - `on_missing`：有依據找不到時的處置，必填
    - `on_uncited`：回答一條依據都沒附時的處置（`MARK` 時 `report.missing` 是空的，要看 `report.action`）。預設 `None` 照常交出（寒暄沒有依據可附），紀錄的
      `evidence` 是空清單；每個回答都該有依據的 agent 要設，不然模型不附依據就繞過查核
    - `checker`：預設 `ExactCitationChecker`

    `BLOCK`、`REWRITE` 只會呼叫 `withhold`，`MARK` 與沒有問題只會呼叫 `deliver`。重寫的次數上限由
    項目用函式形式的處置控制，kit 不數。
    """

    def __init__(
        self,
        *,
        on_missing: CitationPolicy,
        on_uncited: CitationPolicy | None = None,
        checker: CitationChecker | None = None,
    ) -> None:
        # 從設定檔讀來的處置可能漏了或是字串；`None` 不擋的話，找不到的依據會照樣交出
        if not _is_policy(on_missing):
            raise TypeError(f"on_missing 要是 CitationAction 或函式：{on_missing!r}")
        if on_uncited is not None and not _is_policy(on_uncited):
            raise TypeError(f"on_uncited 要是 CitationAction、函式或 None：{on_uncited!r}")
        self._on_missing = on_missing
        self._on_uncited = on_uncited
        self._checker: CitationChecker = checker if checker is not None else ExactCitationChecker()

    # state 的型別由項目的圖決定，kit 不知道（同 NodeBase）
    @abstractmethod
    async def cited(self, state: Any) -> CitedAnswer:
        """這次回答附的依據，與這次執行取到的來源。"""

    @abstractmethod
    async def deliver(self, state: Any, report: CitationReport) -> Mapping[str, object]:
        """交出回答，回 state 的更新。`report.action` 是 `MARK` 時，`report.missing` 是要標出來的。"""

    @abstractmethod
    async def withhold(self, state: Any, report: CitationReport) -> Mapping[str, object]:
        """不交出回答，回 state 的更新。`report.action` 分得出是 `BLOCK` 還是 `REWRITE`。"""

    async def __call__(self, state: Any) -> Mapping[str, object]:
        answer = await self.cited(state)
        citations = tuple(answer.citations)
        results = tuple(await self._checker.check(citations, answer.sources)) if citations else ()
        # 少回一筆而不擋的話，那一條就沒查過也照樣交出
        if tuple(r.citation for r in results) != citations:
            raise ValueError(f"{type(self._checker).__qualname__} 回的結果與依據對不上：每條依據要一筆、順序相同")
        report = CitationReport(results, self._action(state, results))
        if report.action is CitationAction.REWRITE:
            # 這一版不會交出去，不進紀錄：`evidence` 是累加的，進了會跟下一版的依據混在一起
            logger.info("[citation] 交回重寫 | 依據 {} 條，找不到 {} 條", len(results), len(report.missing))
            return await self.withhold(state, report)
        submit_record_part(evidence=[_evidence(r, report.action) for r in results])
        if report.action is CitationAction.BLOCK:
            return await self.withhold(state, report)
        return await self.deliver(state, report)

    def _action(self, state: Any, results: tuple[CitationResult, ...]) -> CitationAction | None:
        if results and all(r.found for r in results):
            return None
        policy = self._on_missing if results else self._on_uncited
        if policy is None:
            return None
        # CitationAction(...)：處置寫錯值時在這裡丟錯，不會落到「照常交出」
        return CitationAction(policy if isinstance(policy, CitationAction) else policy(state, results))


def _evidence(result: CitationResult, action: CitationAction | None) -> dict[str, object]:
    """查核結果 → 紀錄的 `evidence` 一項。`source`、`label`、`excerpt` 可能是模型寫的，空的或含存不進去的字元也要記得下來。"""
    c = result.citation
    check: dict[str, object] = {"found": result.found}
    if not result.found:
        check["reason"] = _storable(result.reason or "")
        if action is not None:
            check["action"] = action.value
    source = _storable(c.source) or "（沒有寫來源）"
    return {
        "source": source,
        "label": _storable(c.label) or source,
        "url": None if c.url is None else _storable(c.url),
        "excerpt": None if c.excerpt is None else _storable(c.excerpt),
        "version": c.version,
        "readAt": c.read_at,
        "check": check,
    }


def _storable(text: str | None) -> str:
    """拿掉 Postgres 的 jsonb 不收的 NUL 與落單的 surrogate。模型的 JSON 漏了欄位時會是 None。"""
    return (text or "").replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


__all__ = [
    "Citation",
    "CitationAction",
    "CitationChecker",
    "CitationGate",
    "CitationPolicy",
    "CitationReport",
    "CitationResult",
    "CitedAnswer",
    "ExactCitationChecker",
    "Source",
    "normalize",
]
