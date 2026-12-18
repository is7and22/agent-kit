"""範例業務：虛構的「會議紀錄」集合。內容、人名、號碼全是假的。

- `meeting_collection`：一個集合，第一件寫會議主題，其餘是發言，時間分散在幾天裡
- `FakeModel`：依提示詞名稱（config 的 `prompt.name`）回固定的答案，記每次呼叫
- `make_config`：組一份 `DocflowConfig`
"""
from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from langchain_core.messages import AIMessage

from dev.docflow import (
    Collection,
    DocflowConfig,
    FieldSpec,
    Item,
    Level,
    LlmExtractor,
    LlmReviser,
    LlmSummarizer,
    RubricItem,
    StepJudge,
    TreeCombiner,
)
from dev.docflow.model import CheckResult, Output, Review

SPEAKERS = ("甲", "乙", "丙", "丁")
TOPIC = "季度排程檢討"
FIXED = "（已修正）"


def meeting_collection(cid: str, n_items: int = 60, *, missing: tuple[str, ...] = (),
                       start: datetime = datetime(2030, 1, 6, 9, 0)) -> Collection:
    items = [Item(id=f"{cid}-0000", collection_id=cid, seq=0, time=start,
                  text=f"會議主題：{TOPIC}。記錄人：戊。", fields={"room": "A"})]
    for n in range(1, n_items):
        speaker = SPEAKERS[n % len(SPEAKERS)]
        items.append(Item(
            id=f"{cid}-{n:04d}", collection_id=cid, seq=n,
            time=start + timedelta(days=n // 25, minutes=n),
            text=f"{speaker}發言：第 {n} 項待辦，下週前完成初稿，聯絡分機 5550{n % 10}12。",
            fields={"room": "A" if n % 3 else "B"}))
    return Collection(id=cid, kind="meeting-notes", meta={"title": f"假會議 {cid}"}, items=tuple(items),
                      missing=missing)


class DictLoader:
    def __init__(self, collections: Mapping[str, Collection]) -> None:
        self.collections = dict(collections)

    def load(self, source: Any) -> Collection:
        return self.collections[str(source)]


class MaskDigits:
    """把四位以上的數字遮掉。"""

    def redact(self, item: Item) -> Item:
        return replace(item, text=re.sub(r"\d{4,}", "＊＊＊＊", item.text))


class RaisingRedactor:
    def redact(self, item: Item) -> Item:
        raise RuntimeError(f"遮蔽規則壞了：{item.text}")


class EmptyRedactor:
    def redact(self, item: Item) -> Item:
        return replace(item, text="")


@dataclass
class FakeModel:
    """依提示詞名稱回答。

    - 摘要：回「<組標籤> 摘要：N 件」
    - 合併：回「合併摘要：<份數> 份」
    - 抽取：`topic` 帶真的引文（第一件的「會議主題：…」），`owner` 帶編出來的引文（驗證要清掉）
    - 評審：產出裡「（已修正）」出現 `fix_needed` 次以上才過
    - 改寫：原文加一個「（已修正）」
    """

    fix_needed: int = 0
    latency: float = 0.0
    calls: Counter[str] = field(default_factory=Counter)

    @property
    def total(self) -> int:
        return sum(self.calls.values())

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> AIMessage:
        name = (config or {}).get("metadata", {}).get("prompt.name", "")
        self.calls[name] += 1
        if self.latency:
            await asyncio.sleep(self.latency)
        text = input[-1].content
        return AIMessage(content=self._answer(name, text))

    def _answer(self, name: str, text: str) -> str:
        if name == "docflow.summarize":
            label = re.search(r"這一組：(.*)", text)
            count = len(re.findall(r"^\[", text, re.M))
            return f"{label.group(1) if label else ''} 摘要：{count} 件"
        if name == "docflow.combine":
            parts = len(re.findall(r"^第 \d+ 份：", text, re.M))
            return f"合併摘要：{parts} 份"
        if name == "docflow.extract":
            m = re.search(r"^\[([^\]]+)\] (會議主題：[^。]+)", text, re.M)
            topic = {"value": TOPIC, "item_id": m.group(1), "quote": m.group(2)} if m else None
            owner = {"value": "己", "item_id": m.group(1) if m else "", "quote": "負責人：己"}
            return "```json\n" + json.dumps({"fields": {"topic": topic, "owner": owner}}, ensure_ascii=False) + "\n```"
        if name == "docflow.judge":
            body = text.split("受審的產出：", 1)[-1]
            ok = body.count(FIXED) >= self.fix_needed
            ids = re.findall(r"^- ([\w.-]+)：", text.split("審查項目：", 1)[-1].split("原文：", 1)[0], re.M)
            return json.dumps({"results": [
                {"id": i, "passed": ok, "score": 0.0, "reason": "有依據" if ok else "有一句找不到出處",
                 "item_id": "", "quote": ""} for i in ids]}, ensure_ascii=False)
        if name == "docflow.revise":
            return text.split("原摘要：\n", 1)[-1].strip() + FIXED
        raise AssertionError(f"沒預期的提示詞：{name}")


class NonEmptyTopic:
    """規則檢查：topic 欄位要有值。"""

    def check(self, output: Output) -> CheckResult:
        ok = bool(output.fields.get("topic"))
        return CheckResult(check_id="rule.topic", passed=ok, reason="" if ok else "topic 是空的")


SCHEMA = (FieldSpec("topic", "會議主題"), FieldSpec("owner", "負責人"))
RUBRIC = (RubricItem("grounded", "每句都有原文依據"), RubricItem("tone", "語氣平實", blocking=False))


def make_config(collections: Mapping[str, Collection], model: FakeModel, *, max_revisions: int = 1,
                **overrides: Any) -> DocflowConfig:
    values: dict[str, Any] = {
        "loader": DictLoader(collections), "redactor": MaskDigits(),
        "summarizer": LlmSummarizer(model), "combiner": TreeCombiner(model, fan_in=4),
        "extractor": LlmExtractor(model), "schema": SCHEMA, "rule_checks": (NonEmptyTopic(),),
        "judge": StepJudge(model), "rubric": RUBRIC, "reviser": LlmReviser(model),
        "max_revisions": max_revisions,
    }
    values.update(overrides)
    return DocflowConfig(**values)


class MaxLength:
    """關卡：產出文字不超過 `limit` 字。"""

    def __init__(self, limit: int) -> None:
        self.limit = limit

    def check(self, output: Output) -> CheckResult:
        ok = len(output.text) <= self.limit
        return CheckResult(check_id="gate.max_length", passed=ok, reason="" if ok else f"超過 {self.limit} 字")


class AppendMark:
    """定稿處理：產出後面接 `mark`。"""

    def __init__(self, mark: str = "（定稿）") -> None:
        self.mark = mark

    async def run(self, output: Output, review: Review) -> Output:
        return replace(output, text=output.text + self.mark)


def fixed_empty_output(collection: Collection) -> Output:
    return Output(id="", collection_id=collection.id, level=Level.FINAL, text="本批沒有內容")


def first_review(reviews: Any) -> Review:
    return reviews[0]


def routed_overrides() -> dict[str, Any]:
    """四個路由設定點全設的值（graphdoc 與測試共用）。"""
    return {"redact_retries": 2, "on_empty_item": "skip", "empty_output": fixed_empty_output,
            "gates_after_combine": (MaxLength(10_000),), "gates_after_revise": (MaxLength(10_000),),
            "gates_after_finalize": (MaxLength(10_000),), "select_review": first_review,
            "finalize": AppendMark()}
