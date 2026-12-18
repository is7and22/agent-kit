"""實測：拆成 12 個節點會不會比較慢、checkpoint 會不會變大。

同一個假集合（預設 1200 件），模型換成固定延遲的假模型，跑三組：

| 組 | 圖 | state 放什麼 |
|---|---|---|
| 3 節點 | 準備（載入＋遮蔽＋分組＋選範例）→ 產出（摘要＋合併＋抽取）→ 審稿（規則＋評審＋彙總＋改寫） | id 與 hash |
| 12 節點 | `build_inner_graph` 組出的圖 | id 與 hash |
| 12 節點、全文進 state | 一樣 12 個節點，項目全文、遮蔽後全文、每組摘要都放 state | 全文 |

量總時間與 checkpoint 寫入位元組數（checkpoint 本身加每個節點的 writes，以 checkpointer 的序列化器算）。

    uv run python -m dev.docflow.bench_nodes --pg-url postgresql://...   # Postgres
    uv run python -m dev.docflow.bench_nodes --sqlite /tmp/bench.db      # 沒有 Postgres 時

要選用安裝 `dev-docflow[bench]`。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, TypedDict

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from dev.docflow.config import DocflowConfig
from dev.docflow.defaults import OUTPUT_CHECK, DefaultGrouper, review_score
from dev.docflow.graph import build_inner_graph
from dev.docflow.llm_parts import (
    LlmExtractor,
    LlmReviser,
    LlmSummarizer,
    StepJudge,
    TreeCombiner,
    default_prompt,
    items_text,
)
from dev.docflow.model import CheckResult, Collection, Group, Item, Level, Output, Verdict, collection_hash
from dev.docflow.parts import FieldSpec, RubricItem
from dev.docflow.store import InMemoryDocStore

SCHEMA = (FieldSpec("topic", "主題"),)
RUBRIC = (RubricItem("grounded", "每句都有原文依據"),)


class FixedLatencyModel:
    """每次呼叫睡固定秒數，依提示詞名稱回短答案。評審一律過。"""

    def __init__(self, latency: float) -> None:
        self.latency = latency
        self.calls = 0

    async def ainvoke(self, input: Sequence[BaseMessage], config: RunnableConfig | None = None) -> BaseMessage:
        self.calls += 1
        await asyncio.sleep(self.latency)
        name = ((config or {}).get("metadata") or {}).get("prompt.name", "")
        if name == "docflow.extract":
            return AIMessage(content=json.dumps({"fields": {"topic": None}}))
        if name == "docflow.judge":
            return AIMessage(content=json.dumps({"results": [{"id": "grounded", "passed": True}]}))
        return AIMessage(content=f"{name} 的假答案")


def fake_collection(cid: str, n: int) -> Collection:
    start = datetime(2030, 1, 1, 9, 0)
    body = "這是一段假的內容，用來佔篇幅。" * 12
    items = tuple(Item(id=f"{cid}-{k:05d}", collection_id=cid, seq=k, time=start + timedelta(hours=k),
                       text=f"第 {k} 件：{body}") for k in range(n))
    return Collection(id=cid, kind="bench", items=items)


class _Loader:
    def __init__(self, collection: Collection) -> None:
        self.collection = collection

    def load(self, source: str) -> Collection:
        return self.collection


class _Redactor:
    def redact(self, item: Item) -> Item:
        return replace(item, text=item.text.replace("假", "＊"))


def make_config(collection: Collection, model: FixedLatencyModel) -> DocflowConfig:
    return DocflowConfig(
        loader=_Loader(collection), redactor=_Redactor(), summarizer=LlmSummarizer(model),
        combiner=TreeCombiner(model, fan_in=4), extractor=LlmExtractor(model), schema=SCHEMA,
        judge=StepJudge(model), rubric=RUBRIC, reviser=LlmReviser(model), max_revisions=1,
        grouper=DefaultGrouper(max_per_segment=50))


# ── 量 checkpoint 寫入 ────────────────────────────────


@dataclass
class Meter:
    bytes: int = 0
    puts: int = 0


def metered(saver: BaseCheckpointSaver, meter: Meter) -> BaseCheckpointSaver:
    """包住 `aput` 與 `aput_writes`，用 checkpointer 自己的序列化器算位元組數。"""
    put, put_writes = saver.aput, saver.aput_writes

    async def aput(config: RunnableConfig, checkpoint: Any, metadata: Any, new_versions: Any) -> RunnableConfig:
        meter.bytes += len(saver.serde.dumps_typed(checkpoint)[1])
        meter.puts += 1
        return await put(config, checkpoint, metadata, new_versions)

    async def aput_writes(config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str,
                          task_path: str = "") -> None:
        meter.bytes += sum(len(saver.serde.dumps_typed(value)[1]) for _, value in writes)
        await put_writes(config, writes, task_id, task_path)

    # 動態寫法：替換實例上的兩個方法量位元組，不改 checkpointer 的類別
    saver.aput = aput  # type: ignore[method-assign]
    saver.aput_writes = aput_writes  # type: ignore[method-assign]
    return saver


# ── 對照組：通用的步驟串 ────────────────────────────────


class BenchState(TypedDict, total=False):
    source: str
    ctx: dict[str, Any]


Step = Callable[[dict[str, Any]], Awaitable[None]]


class Steps:
    """同一批部分實作拆成 12 步。`in_state=True` 時全文放 ctx（ctx 進 state），否則放記憶體 store。"""

    def __init__(self, config: DocflowConfig, *, in_state: bool) -> None:
        self.c = config
        self.in_state = in_state
        self.store = InMemoryDocStore()
        self.prompt = default_prompt("summarize")

    async def _texts(self, ctx: dict[str, Any], key: str) -> list[Item]:
        if self.in_state:
            return [Item(**row) for row in ctx[key]]
        return await self.store.redacted(ctx["cid"]) if key == "redacted" else await self.store.items(ctx["cid"])

    async def load(self, ctx: dict[str, Any]) -> None:
        col = self.c.loader.load(ctx["source"])
        ctx.update(cid=col.id, chash=collection_hash(col, col.items), round=0)
        if self.in_state:
            ctx["items"] = [_row(i) for i in col.items]
        else:
            await self.store.put_collection(col)

    async def redact(self, ctx: dict[str, Any]) -> None:
        assert self.c.redactor is not None
        done = [self.c.redactor.redact(i) for i in await self._texts(ctx, "items")]
        if self.in_state:
            ctx["redacted"] = [_row(i) for i in done]
        else:
            await self.store.put_redacted(ctx["cid"], done)

    async def group(self, ctx: dict[str, Any]) -> None:
        ctx["groups"] = [list(g.item_ids) for g in self.c.grouper.group(await self._texts(ctx, "redacted"))]

    async def select_examples(self, ctx: dict[str, Any]) -> None:
        ctx["examples"] = []

    async def summarize(self, ctx: dict[str, Any]) -> None:
        by_id = {i.id: i for i in await self._texts(ctx, "redacted")}
        outs = await asyncio.gather(*(
            self.c.summarizer.run(Group(id=f"g{n}", item_ids=tuple(ids)), [by_id[i] for i in ids], self.prompt, [])
            for n, ids in enumerate(ctx["groups"])))
        await self._put(ctx, "summaries", [o.text for o in outs])

    async def combine(self, ctx: dict[str, Any]) -> None:
        texts = await self._get(ctx, "summaries")
        out = await self.c.combiner.run([Output(id=str(n), collection_id=ctx["cid"], level=Level.GROUP, text=t)
                                         for n, t in enumerate(texts)], self.c.combine_budget)
        await self._put(ctx, "combined", out.text)

    async def extract(self, ctx: dict[str, Any]) -> None:
        sources = {i.id: i.text for i in await self._texts(ctx, "redacted")}
        got = await self.c.extractor.run(await self._get(ctx, "combined"), self.c.schema, sources)
        await self._put(ctx, "final", {"text": await self._get(ctx, "combined"), "fields": dict(got.fields)})

    async def rule_check(self, ctx: dict[str, Any]) -> None:
        ctx["checks"] = []

    async def judge(self, ctx: dict[str, Any]) -> None:
        assert self.c.judge is not None
        final = await self._get(ctx, "final")
        out = Output(id="f", collection_id=ctx["cid"], level=Level.FINAL, text=final["text"], fields=final["fields"])
        source = items_text(await self._texts(ctx, "redacted"))[:self.c.judge_source_budget]
        results = await self.c.judge.judge(out, source, self.c.rubric)
        ctx["checks"] = [{"check_id": r.check_id, "passed": r.passed, "blocking": r.blocking} for r in results]

    async def aggregate(self, ctx: dict[str, Any]) -> None:
        results = [CheckResult(**r) for r in ctx["checks"]]
        results.append(CheckResult(check_id=OUTPUT_CHECK, passed=bool((await self._get(ctx, "final"))["text"])))
        verdict = self.c.resolved_aggregator().decide(results, ctx["round"])
        ctx.update(verdict=verdict.value, score=review_score(results))

    async def revise(self, ctx: dict[str, Any]) -> None:
        if ctx["verdict"] != Verdict.REVISE.value or self.c.reviser is None:
            return
        final = await self._get(ctx, "final")
        out = Output(id="f", collection_id=ctx["cid"], level=Level.FINAL, text=final["text"], fields=final["fields"])
        new = await self.c.reviser.run(out, [CheckResult(**r) for r in ctx["checks"] if not r["passed"]])
        await self._put(ctx, "final", {"text": new.text, "fields": dict(new.fields)})
        ctx["round"] += 1

    def all(self) -> list[Step]:
        return [self.load, self.redact, self.group, self.select_examples, self.summarize, self.combine,
                self.extract, self.rule_check, self.judge, self.aggregate, self.revise]

    async def _put(self, ctx: dict[str, Any], key: str, value: Any) -> None:
        if self.in_state:
            ctx[key] = value
        else:
            await self.store.put_step((ctx["chash"], key, ""), value)
            ctx[key] = f"{ctx['cid']}:{key}"

    async def _get(self, ctx: dict[str, Any], key: str) -> Any:
        return ctx[key] if self.in_state else await self.store.step((ctx["chash"], key, ""))


def _row(item: Item) -> dict[str, Any]:
    return {"id": item.id, "collection_id": item.collection_id, "seq": item.seq, "text": item.text,
            "time": item.time}


def chain_graph(nodes: Sequence[Sequence[Step]], saver: BaseCheckpointSaver) -> Any:
    """一個節點跑一串步驟；節點依序相連。"""
    g = StateGraph(BenchState)
    names = []
    for n, steps in enumerate(nodes):
        async def node(state: BenchState, steps: Sequence[Step] = steps) -> dict[str, Any]:
            ctx = dict(state.get("ctx") or {"source": state["source"]})
            for step in steps:
                await step(ctx)
            return {"ctx": ctx}
        names.append(f"n{n}")
        g.add_node(names[-1], node)  # type: ignore[call-overload]
    g.add_edge(START, names[0])
    for a, b in zip(names, names[1:], strict=False):
        g.add_edge(a, b)
    g.add_edge(names[-1], END)
    return g.compile(checkpointer=saver)


# ── 跑 ───────────────────────────────────────────────


@dataclass(frozen=True)
class Row:
    name: str
    nodes: int
    seconds: float
    bytes: int
    puts: int
    model_calls: int


async def run_variant(name: str, n_items: int, latency: float, saver: BaseCheckpointSaver) -> Row:
    collection = fake_collection(f"bench-{name}", n_items)
    model = FixedLatencyModel(latency)
    config = make_config(collection, model)
    meter = Meter()
    saver = metered(saver, meter)
    run: RunnableConfig = {"configurable": {"thread_id": f"bench-{name}-{time.time_ns()}"}}
    if name == "12":
        graph = build_inner_graph(config, InMemoryDocStore(), checkpointer=saver)
        nodes = 13
    elif name == "3":
        s = Steps(config, in_state=False).all()
        graph = chain_graph([s[0:4], s[4:7], s[7:11]], saver)
        nodes = 3
    else:
        graph = chain_graph([[step] for step in Steps(config, in_state=True).all()], saver)
        nodes = 11
    started = time.perf_counter()
    try:
        await graph.ainvoke({"source": collection.id}, run)
    finally:
        # 還原，下一組用同一個 checkpointer
        for attr in ("aput", "aput_writes"):
            saver.__dict__.pop(attr, None)
    elapsed = time.perf_counter() - started
    return Row(name, nodes, elapsed, meter.bytes, meter.puts, model.calls)


@asynccontextmanager
async def open_saver(pg_url: str | None, sqlite: str | None) -> AsyncIterator[tuple[str, BaseCheckpointSaver]]:
    if pg_url:
        from dev.infra.checkpointer import open_postgres_checkpointer
        async with open_postgres_checkpointer(pg_url, schema="docflow_bench") as pg:
            yield "Postgres", pg
        return
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async with AsyncSqliteSaver.from_conn_string(sqlite or ":memory:") as lite:
        yield "sqlite", lite


LABELS = {"3": "3 節點（部分併在函式裡）", "12": "12 節點（build_inner_graph）", "full": "12 節點、全文進 state"}


async def main_async(args: argparse.Namespace) -> list[Row]:
    rows = []
    async with open_saver(args.pg_url, args.sqlite) as (kind, saver):
        print(f"checkpointer：{kind}；{args.items} 件；假模型每次 {args.latency * 1000:.0f} ms；每組重複 {args.repeat} 次取中位數")
        for name in ("3", "12", "full"):
            runs = [await run_variant(name, args.items, args.latency, saver) for _ in range(args.repeat)]
            runs.sort(key=lambda r: r.seconds)
            rows.append(runs[len(runs) // 2])
    print("| 組 | 圖上節點 | 總時間（秒） | checkpoint 寫入（KB） | checkpoint 次數 | 模型呼叫 |")
    print("|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {LABELS[r.name]} | {r.nodes} | {r.seconds:.2f} | {r.bytes / 1024:,.0f} | {r.puts} | {r.model_calls} |")
    return rows


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m dev.docflow.bench_nodes", description="拆節點實測")
    parser.add_argument("--items", type=int, default=1200)
    parser.add_argument("--latency", type=float, default=0.02, help="假模型每次呼叫的秒數")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--pg-url", help="Postgres 連線字串；不給就用 sqlite")
    parser.add_argument("--sqlite", help="sqlite 檔路徑；不給用記憶體裡的 sqlite")
    asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
