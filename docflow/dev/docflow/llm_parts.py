"""呼叫模型的預設實作：摘要、合併、抽取、模型評審、改寫。

模型由呼叫端注入（任何有 `ainvoke` 的 LangChain 模型）；評審模型可以跟其他部分不同。
提示詞是隨套件發行的 `prompts/*.prompt`（`dev.prompts` 格式），每個實作都能換掉。
每次呼叫的 config 帶提示詞名稱與指紋（`prompt.name`、`prompt.sha`），trace 看得到。

產出的 id、集合 id、組 id、輪次由節點統一蓋上，實作回什麼都會被覆寫。
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from importlib.resources import files
from typing import Any

from langchain_core.messages import HumanMessage

from dev.contracts.llm import extract_text
from dev.docflow.model import CheckResult, Evidence, Example, Group, Item, Level, Output
from dev.docflow.parts import ChatModel, Extraction, FieldSpec, RubricItem
from dev.prompts import Prompt, PromptLibrary

PROMPTS = PromptLibrary(files("dev.docflow") / "prompts")


def default_prompt(part: str) -> Prompt:
    """隨套件發行的提示詞：`summarize`、`combine`、`extract`、`judge`、`revise`。"""
    return PROMPTS.load(f"docflow.{part}")


async def ask(model: ChatModel, prompt: Prompt, **values: object) -> str:
    """代入提示詞、呼叫模型、回文字。"""
    rendered = prompt.render(**values)
    response = await model.ainvoke([HumanMessage(content=rendered.text)],
                                   config={"metadata": rendered.metadata})
    # 動態取值：ChatModel 只約定回 BaseMessage，測試替身或包裝過的模型可能直接回字串
    return extract_text(getattr(response, "content", response))


_FENCED = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_json(text: str) -> Any:
    """模型回的 JSON：容許包在 ``` 裡、前後有說明文字。解析不了 raise ValueError。"""
    fenced = _FENCED.search(text)
    candidate = fenced.group(1) if fenced else text
    start, end = candidate.find("{"), candidate.rfind("}")
    if start < 0 or end < start:
        raise ValueError("模型回應裡沒有 JSON 物件")
    return json.loads(candidate[start:end + 1])


def items_text(items: Sequence[Item]) -> str:
    return "\n".join(f"[{i.id}] {i.text}" for i in items)


def model_id(model: object) -> str:
    """模型的識別：類別名加模型名稱。進冪等鍵，換模型就重算。"""
    name = getattr(model, "model_name", None) or getattr(model, "model", None)  # 動態取值：LangChain 各家欄位名不同
    return f"{type(model).__name__}:{name or ''}"


def _norm(text: str) -> str:
    """比對引文用：去掉所有空白。中文的空白多半是排版，不是內容。"""
    return "".join(text.split())


# ── 摘要 ─────────────────────────────────────────────


class LlmSummarizer:
    def __init__(self, model: ChatModel) -> None:
        self.model = model

    def settings(self) -> str:
        """提示詞由節點傳入、已在冪等鍵裡；這裡只帶模型。"""
        return model_id(self.model)

    async def run(self, group: Group, items: Sequence[Item], prompt: Prompt,
                  examples: Sequence[Example]) -> Output:
        shown = "\n\n".join(f"範例 {n + 1}\n原文：{e.source}\n摘要：{e.summary}"
                            for n, e in enumerate(examples)) or "（無）"
        text = await ask(self.model, prompt, label=group.label, examples=shown, text=items_text(items))
        return Output(id="", collection_id=items[0].collection_id if items else "", level=Level.GROUP,
                      text=text.strip(), group_id=group.id)


# ── 合併 ─────────────────────────────────────────────


def only_one(outputs: Sequence[Output]) -> bool:
    """預設的跳過條件：只有一份就不必合併。"""
    return len(outputs) == 1


class _Combiner:
    def __init__(self, model: ChatModel | None = None, *, prompt: Prompt | None = None,
                 skip_if: Callable[[Sequence[Output]], bool] = only_one) -> None:
        self.model = model
        self.prompt = prompt or default_prompt("combine")
        self.skip_if = skip_if

    def settings(self) -> str:
        return "|".join((model_id(self.model) if self.model else "", self.prompt.sha,
                         getattr(self.skip_if, "__qualname__", repr(self.skip_if)),  # 動態取值：可能是 partial
                         str(getattr(self, "fan_in", ""))))  # 動態取值：只有 TreeCombiner 有

    async def run(self, outputs: Sequence[Output], budget: int) -> Output:
        if not outputs:
            raise ValueError("沒有可合併的產出")
        if self.skip_if(outputs):
            text = "\n\n".join(o.text for o in outputs)
        else:
            text = await self._combine([o.text for o in outputs], budget)
        return Output(id="", collection_id=outputs[0].collection_id, level=Level.COMBINE, text=text.strip())

    async def _combine(self, texts: list[str], budget: int) -> str:
        raise NotImplementedError

    async def _ask(self, texts: Sequence[str]) -> str:
        if self.model is None:
            raise ValueError(f"{type(self).__name__} 要注入模型")
        joined = "\n\n".join(f"第 {n + 1} 份：\n{t}" for n, t in enumerate(texts))
        return await ask(self.model, self.prompt, text=joined)


class ConcatCombiner(_Combiner):
    """串接，不呼叫模型。"""

    async def _combine(self, texts: list[str], budget: int) -> str:
        return "\n\n".join(texts)


class MapReduceCombiner(_Combiner):
    """一次合併全部。超過預算直接 raise：截斷會靜靜丟掉後面幾段。超過就改用 `TreeCombiner`。"""

    async def _combine(self, texts: list[str], budget: int) -> str:
        size = sum(len(t) for t in texts)
        if size > budget:
            raise ValueError(f"合併輸入 {size} 字超過預算 {budget}，改用 TreeCombiner")
        return await self._ask(texts)


class RefineCombiner(_Combiner):
    """依序精煉：目前的合併結果加下一份，再合併一次。"""

    async def _combine(self, texts: list[str], budget: int) -> str:
        current = texts[0]
        for nxt in texts[1:]:
            current = await self._ask([current, nxt])
        return current


class TreeCombiner(_Combiner):
    """分層合併：每次把相鄰的幾份（至多 `fan_in` 份、合計不超過預算）合成一份，直到剩一份。"""

    def __init__(self, model: ChatModel | None = None, *, fan_in: int = 4, prompt: Prompt | None = None,
                 skip_if: Callable[[Sequence[Output]], bool] = only_one) -> None:
        super().__init__(model, prompt=prompt, skip_if=skip_if)
        if fan_in < 2:
            raise ValueError("fan_in 至少 2")
        self.fan_in = fan_in

    async def _combine(self, texts: list[str], budget: int) -> str:
        level = texts
        while len(level) > 1:
            batches: list[list[str]] = [[]]
            for text in level:
                batch = batches[-1]
                if batch and (len(batch) >= self.fan_in or sum(map(len, batch)) + len(text) > budget):
                    batches.append([text])
                else:
                    batch.append(text)
            if len(batches) == len(level):   # 每份都單獨超過預算：硬兩兩合併，免得不收斂
                batches = [level[n:n + 2] for n in range(0, len(level), 2)]
            level = [await self._ask(b) if len(b) > 1 else b[0] for b in batches]
        return level[0]


# ── 抽取 ─────────────────────────────────────────────


class LlmExtractor:
    """結構化輸出加引文驗證。引文要逐字出現在它指的那一件原文裡（去掉空白後比對），
    對不回去就把那個值設成 None：模型編出來的引文跟真的長得一樣，不驗就分不出來。

    `source_budget` 是送進提示詞的原文字數上限，超過的項目不送（引文對不回就會被清空）。
    """

    def __init__(self, model: ChatModel, *, prompt: Prompt | None = None, source_budget: int = 20_000) -> None:
        self.model = model
        self.prompt = prompt or default_prompt("extract")
        self.source_budget = source_budget

    def settings(self) -> str:
        return f"{model_id(self.model)}|{self.prompt.sha}|{self.source_budget}"

    async def run(self, text: str, schema: Sequence[FieldSpec], sources: Mapping[str, str]) -> Extraction:
        if not schema:
            return Extraction(fields={})
        shown, used = [], 0
        for item_id, body in sources.items():
            if used + len(body) > self.source_budget:
                break
            shown.append(f"[{item_id}] {body}")
            used += len(body)
        raw = await ask(self.model, self.prompt, text=text,
                        schema="\n".join(f"- {f.name}：{f.description}" for f in schema),
                        sources="\n".join(shown))
        error = ""
        try:
            data = parse_json(raw).get("fields", {})
        except (ValueError, AttributeError):
            data, error = {}, "抽取回應解析不了"
        fields: dict[str, Any] = {}
        evidence: dict[str, tuple[Evidence, ...]] = {}
        for spec in schema:
            entry = data.get(spec.name) if isinstance(data, dict) else None
            value = entry.get("value") if isinstance(entry, dict) else None
            item_id = str(entry.get("item_id") or "") if isinstance(entry, dict) else ""
            quote = str(entry.get("quote") or "") if isinstance(entry, dict) else ""
            if value is not None and quote.strip() and _norm(quote) in _norm(sources.get(item_id, "")):
                fields[spec.name] = value
                evidence[spec.name] = (Evidence(item_id=item_id, quote=quote),)
            else:
                fields[spec.name] = None
        return Extraction(fields=fields, evidence=evidence, error=error)


# ── 模型評審 ─────────────────────────────────────────


DEFAULT_STEPS = (
    "逐句讀受審的產出，找出每一句的主張",
    "每個主張到原文裡找出處；找不到就算沒有依據",
    "逐項對照審查項目，依判定方式給結果，理由寫一句，附原文引文",
)


class StepJudge:
    """固定評估步驟的模型評審。

    - `mode="binary"`：用模型回的 `passed`
    - `mode="score"`：用模型回的 `score`（0 到 1），`>= threshold` 算過

    模型沒回到的審查項目、回應解析不了：一律算不過，理由寫明。不當作過：評審壞了不該讓產出直接放行。
    """

    def __init__(self, model: ChatModel, *, steps: Sequence[str] = DEFAULT_STEPS, mode: str = "binary",
                 threshold: float = 0.7, prompt: Prompt | None = None) -> None:
        if mode not in ("binary", "score"):
            raise ValueError("mode 只能是 binary 或 score")
        self.model = model
        self.steps = tuple(steps)
        self.mode = mode
        self.threshold = threshold
        self.prompt = prompt or default_prompt("judge")

    async def judge(self, output: Output, source: str, rubric: Sequence[RubricItem]) -> list[CheckResult]:
        if not rubric:
            return []
        mode = ("二元：每項回 passed（true／false），score 填 0" if self.mode == "binary"
                else f"分數：每項回 score（0 到 1），passed 填 false；{self.threshold} 以上算過")
        shown = output.text + ("\n\n欄位：" + json.dumps(dict(output.fields), ensure_ascii=False)
                               if output.fields else "")
        raw = await ask(self.model, self.prompt, steps="\n".join(f"{n + 1}. {s}" for n, s in enumerate(self.steps)),
                        mode=mode, rubric="\n".join(f"- {r.id}：{r.question}" for r in rubric),
                        source=source, output=shown)
        try:
            rows = {str(r.get("id")): r for r in parse_json(raw).get("results", []) if isinstance(r, dict)}
            broken = ""
        except (ValueError, AttributeError):
            rows, broken = {}, "評審回應解析不了"
        results = []
        for item in rubric:
            row = rows.get(item.id)
            if row is None:
                results.append(CheckResult(check_id=item.id, passed=False, blocking=item.blocking,
                                           reason=broken or "評審沒有回這一項", score=0.0))
                continue
            try:
                score = float(row.get("score") or 0.0)
            except (TypeError, ValueError):
                results.append(CheckResult(check_id=item.id, passed=False, blocking=item.blocking,
                                           reason="評審回的分數不是數字", score=0.0))
                continue
            passed = bool(row.get("passed")) if self.mode == "binary" else score >= self.threshold
            quote, item_id = str(row.get("quote") or ""), str(row.get("item_id") or "")
            results.append(CheckResult(
                check_id=item.id, passed=passed, blocking=item.blocking, reason=str(row.get("reason") or ""),
                evidence=(Evidence(item_id=item_id, quote=quote),) if quote else (),
                score=score if self.mode == "score" else (1.0 if passed else 0.0)))
        return results


# ── 改寫 ─────────────────────────────────────────────


class LlmReviser:
    """只帶不合格項與證據重寫。欄位沿用原版。"""

    def __init__(self, model: ChatModel, *, prompt: Prompt | None = None) -> None:
        self.model = model
        self.prompt = prompt or default_prompt("revise")

    async def run(self, output: Output, failed: Sequence[CheckResult]) -> Output:
        lines = []
        for r in failed:
            quotes = "；".join(f"[{e.item_id}] {e.quote}" for e in r.evidence)
            lines.append(f"- {r.check_id}：{r.reason}" + (f"（證據：{quotes}）" if quotes else ""))
        text = await ask(self.model, self.prompt, failed="\n".join(lines), output=output.text)
        return Output(id="", collection_id=output.collection_id, level=Level.FINAL, text=text.strip(),
                      fields=output.fields, evidence=output.evidence, round=output.round + 1)
