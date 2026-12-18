"""建構器：一份 `DocflowConfig` 組出內層圖（處理一個集合）與外層圖（實驗）。

## 內層圖

    load → redact ─┬→ group → select_examples ─(每組一個 Send)→ summarize → combine → extract
                   └→ fail                       └(沒有任何組)→ fail
    extract → rule_check → judge → aggregate ─┬→ revise → rule_check（回頭）
                                              ├→ output
                                              └→ fail

- 每個部分是一個節點，業務換實作不換節點；部分名稱在 `NodeSpec.semantic_tag`（`docflow.<部分>`）
- state 只放 id、hash 與短的值；每個節點回傳前檢查，任何字串超過 `max_state_chars` 就 raise
- 改寫回頭接規則檢查，不接摘要；輪數上限由 `max_revisions` 定，彙總的實作回 REVISE 但輪數
  用完時，路由一律改判 HIGH_RISK
- 遮蔽：沒有 `redactor` 建圖就 raise；遮蔽丟例外或回空字串，集合標 fail，後面任何呼叫模型的
  節點都不會跑；讀遮蔽後的項目找不到時 `DocStore` raise，不退回原文；範例也經同一個 redactor
- 冪等：摘要、合併、抽取的鍵含遮蔽後的文字、範例內容、提示詞指紋與實作的 `settings()`，
  產出 id 帶鍵的指紋

## 路由設定點（`DocflowConfig`）

沒設定的設定點不在圖上加節點，圖與沒有這些設定時相同；有設定才加：

    redact ─(redact_retries、on_empty_item="skip")→ 略過的件不進任何後續節點，記進 Result.skipped
    select_examples ─(沒有任何組，且有 empty_output)→ empty（固定產出，判定 PASS）
    combine → gate ─┬→ extract              （gates_after_combine）
    revise  → gate ─┼→ rule_check           （gates_after_revise）
                    └→ fail                  （任一阻擋項不過，評審不跑）
    aggregate ─(通過或高風險，且有 finalize)→ finalize ─┬→ output
                                                      └→ fail（gates_after_finalize 不過）

- 產出節點挑版本：有 `select_review` 用它，沒有照舊（通過的裡挑，否則全部裡挑 `(score, round)` 最大）
- 關卡、finalize、挑版本都在冪等的步驟之後、每次重跑：改了它們不會沿用舊結果，也不必進冪等鍵

## 外層圖（實驗）

    dataset → run（內層圖當子圖，每筆案例一個 Send）→ experiment → report

外層一律用評估模式建內層圖：選範例排除本集合。
"""
from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from dev.contracts.node_io import node_io, route_labels
from dev.docflow.config import DocflowConfig
from dev.docflow.defaults import OUTPUT_CHECK, FieldMatch, review_score
from dev.docflow.llm_parts import default_prompt, items_text
from dev.docflow.model import (
    CheckResult,
    Collection,
    Example,
    Item,
    Level,
    Output,
    Result,
    Review,
    Skipped,
    Verdict,
    collection_hash,
    settings_hash,
)
from dev.docflow.parts import CombineContext, Part, Redactor, RuleCheck
from dev.docflow.store import DocStore
from dev.eval.canonicalize import canonical_hash
from dev.eval.cases import load_cases, resolve_latest_cases_path
from dev.eval.harness import write_report
from dev.eval.run_tag import build_run_tag, git_short_sha

#: 不是 12 個部分、但在圖上的節點：產出、標失敗、讀資料集、跑內層圖、彙整報告
FRAMEWORK_TAGS = {
    "output": "docflow.output",
    "fail": "docflow.fail",
    "dataset": "docflow.dataset",
    "run": "docflow.run",
    "report": "docflow.report",
    "gate": "docflow.gate",
    "empty": "docflow.empty",
    "finalize": "docflow.finalize",
}


def _merge_map(left: dict[str, str] | None, right: dict[str, str] | None) -> dict[str, str]:
    """平行的摘要各回 `{組 id: 產出 id}`。同一個 thread 重跑時新值蓋舊值。"""
    return {**(left or {}), **(right or {})}


class DocflowState(TypedDict, total=False):
    source: str
    collection_id: str
    collection_hash: str
    status: str
    error: str
    missing_count: int
    group_ids: list[str]
    group_id: str
    example_ids: list[str]
    group_outputs: Annotated[dict[str, str], _merge_map]
    combined_id: str
    output_id: str
    round: int
    verdict: str
    skipped: dict[str, str]


class StateTooLargeError(ValueError):
    """節點要往 state 寫超過上限的字串：全文偷偷進了 state。"""


def check_state_strings(update: Any, limit: int, *, where: str = "") -> None:
    """遞迴檢查一個值裡的字串長度。"""
    if isinstance(update, str):
        if len(update) > limit:
            raise StateTooLargeError(f"{where}：要寫進 state 的字串有 {len(update)} 字，上限 {limit}。"
                                     "全文放 DocStore，state 只放 id")
    elif isinstance(update, Mapping):
        for key, value in update.items():
            check_state_strings(value, limit, where=f"{where}.{key}" if where else str(key))
    elif isinstance(update, (list, tuple, set, frozenset)):
        for value in update:
            check_state_strings(value, limit, where=where)


Node = Callable[[Any], Awaitable[dict[str, Any]]]


def _node(tag: str, limit: int, *, summary: str, label: str, phase: str,
          reads: tuple[str, ...] = (), writes: dict[str, str] | None = None,
          state_type: type = DocflowState) -> Callable[[Node], Any]:
    """節點的共同外殼：掛 `node_io`、部分標籤，回傳前檢查 state 字串長度。"""
    def deco(fn: Node) -> Any:  # 回傳的節點函式交給 StateGraph.add_node，它的型別簽名要具體的 state 型別
        @functools.wraps(fn)
        async def wrapped(state):  # type: ignore[no-untyped-def]
            update = await fn(state)
            check_state_strings(update, limit, where=fn.__name__)
            return update
        wrapped.__annotations__ = {"state": state_type, "return": dict}
        declared = node_io(summary=summary, label=label, phase=phase, reads=reads, writes=writes)(wrapped)
        # 動態寫法：節點函式上掛部分標籤，與 node_io 的標記同一種做法，讀圖時才找得到
        declared.__docflow_tag__ = tag  # type: ignore[attr-defined]
        return declared
    return deco


def node_tag(fn: Any) -> str | None:
    """節點函式上的部分標籤（`docflow.<部分>`）。"""
    return getattr(fn, "__docflow_tag__", None)  # 動態取值：建構器掛上的標記，非 docflow 節點沒有


def _failed(reason: str) -> dict[str, Any]:
    return {"status": Verdict.FAIL.value, "error": reason}


#: 抽取回應解析不了時記的檢查；每一輪都算進去，改寫修不好它，最後是高風險
EXTRACT_CHECK = "docflow.extract_parsed"
#: 不屬於某一輪、每一輪彙總都要算進去的檢查，存在這個輪次
COLLECTION_ROUND = -1
#: finalize 之後的關卡結果存在這個輪次：彙總不讀它
FINALIZE_ROUND = -2
#: 遮蔽回空字串、被略過的那一件記的原因
SKIP_EMPTY = "遮蔽回空字串"


def _fp(key: tuple[str, str, str]) -> str:
    """冪等鍵的指紋，接在產出 id 後面：不同的鍵寫不同的產出，來回切設定不會拿錯。"""
    return settings_hash(list(key))[:10]


def build_inner_graph(config: DocflowConfig, store: DocStore, *,
                      checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """組內層圖。`checkpointer` 由組裝根注入；當子圖用時不給（沿用外層的）。"""
    if config.redactor is None:
        raise ValueError("沒設 Redactor 就不准呼叫模型：DocflowConfig.redactor 必填")
    redactor = config.redactor
    limit = config.max_state_chars
    prompt = config.summarize_prompt or default_prompt("summarize")
    aggregator = config.resolved_aggregator()
    combiner_takes_context = _accepts(config.combiner.run, "context")
    extractor_takes_combined = _accepts(config.extractor.run, "combined")

    @_node(Part.LOAD.tag, limit, summary="Loader 讀進集合，項目全文存進 DocStore；state 只留 id 與 hash",
           label="載入", phase="準備", reads=("source",),
           writes={"collection_id": "str", "collection_hash": "str", "status": "str", "error": "str",
                   "round": "int", "missing_count": "int"})
    async def load(state: DocflowState) -> dict[str, Any]:
        check_state_strings(state["source"], limit, where="source")   # 輸入也是 state：全文不准從這裡進來
        collection = await asyncio.to_thread(config.loader.load, state["source"])
        await store.put_collection(collection)
        return {"collection_id": collection.id,
                "collection_hash": collection_hash(collection, collection.items),
                "status": "running", "error": "", "round": 0, "missing_count": len(collection.missing)}

    skip_empty = config.on_empty_item == "skip"
    redact_writes = {"status": "str", "error": "str"}
    redact_summary = "逐件遮蔽；丟例外或回空字串就整個集合標 fail，不送原文"
    if skip_empty:
        redact_writes["skipped"] = "dict[str, str]"
        redact_summary = "逐件遮蔽；回空字串的件略過並記下 id，丟例外（重試用完）就整個集合標 fail，不送原文"
    elif config.redact_retries:
        redact_summary = "逐件遮蔽；丟例外（重試用完）或回空字串就整個集合標 fail，不送原文"

    @_node(Part.REDACT.tag, limit, summary=redact_summary,
           label="遮蔽", phase="準備", reads=("collection_id",), writes=redact_writes)
    async def redact(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        items = await store.items(cid)
        done: list[Item] = []
        skipped: dict[str, str] = {}
        # 略過模式下每個回傳都帶 skipped：同一個 thread 重跑時蓋掉上次的，失敗時也留著已略過的
        tail: dict[str, Any] = {"skipped": skipped} if skip_empty else {}
        for item in items:
            try:
                got = _redact_with_retries(redactor, item, config.redact_retries)
            except Exception as exc:  # noqa: BLE001 — 遮蔽是項目給的程式，丟什麼都不能讓原文往下送；失敗不吞：轉成集合 fail
                # 原因只記類別名：例外訊息可能含原文
                return {**_failed(f"遮蔽失敗：{type(exc).__name__}"), **tail}
            if skip_empty and got.id == item.id and not (got.text or "").strip():
                skipped[item.id] = SKIP_EMPTY
                continue
            done.append(got)
        kept = [i.id for i in items if i.id not in skipped]
        if [d.id for d in done] != kept:
            return {**_failed("遮蔽失敗：回傳的項目 id 與輸入不同"), **tail}
        empty = [d.id for d in done if not (d.text or "").strip()]
        if empty:
            return {**_failed(f"遮蔽失敗：{len(empty)} 件回空字串"), **tail}
        await store.put_redacted(cid, done)
        return tail

    @route_labels({"group": "遮蔽完成", "fail": "遮蔽失敗"})
    def route_after_redact(state: DocflowState) -> str:
        return "fail" if state.get("status") == Verdict.FAIL.value else "group"

    @_node(Part.GROUP.tag, limit, summary="把遮蔽後的項目分組", label="分組", phase="準備",
           reads=("collection_id",), writes={"group_ids": "list[str]"})
    async def group(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        groups = config.grouper.group(await store.redacted(cid))
        await store.put_groups(cid, groups)
        return {"group_ids": [g.id for g in groups]}

    @_node(Part.SELECT_EXAMPLES.tag, limit, summary="挑摘要用的範例並遮蔽；評估模式一律排除本集合",
           label="選範例", phase="準備", reads=("collection_id",),
           writes={"example_ids": "list[str]", "status": "str", "error": "str"})
    async def select_examples(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        exclude = frozenset({cid}) if config.eval_mode else frozenset()
        picked = []
        if config.examples_k > 0:
            chosen = config.example_selector.select(await _redacted_collection(store, cid), config.examples_k,
                                                    exclude)
            # 實作忘了排除也擋得住：這裡再濾一次
            picked = [e for e in chosen if e.collection_id not in exclude][:config.examples_k]
        # 範例多半是別的集合的原文，跟項目一樣要遮蔽才能送模型
        try:
            masked = [replace(e, source=_redact_text(redactor, e, "source", e.source),
                              summary=_redact_text(redactor, e, "summary", e.summary)) for e in picked]
        except Exception as exc:  # noqa: BLE001 — 同遮蔽節點：丟什麼都不能讓原文往下送；轉成集合 fail
            return {**_failed(f"範例遮蔽失敗：{type(exc).__name__}"), "example_ids": []}
        if any(not (e.source.strip() and e.summary.strip()) for e in masked):
            return {**_failed("範例遮蔽失敗：回空字串"), "example_ids": []}
        await store.put_examples(cid, masked)
        return {"example_ids": [e.id for e in masked]}

    fan_out_labels = ({"summarize": "每組平行摘要", "empty": "沒有任何組（含全部被略過）",
                       "fail": "範例遮蔽失敗"} if config.empty_output is not None else
                      {"summarize": "每組平行摘要", "fail": "沒有任何項目，或範例遮蔽失敗"})

    @route_labels(fan_out_labels)
    def fan_out(state: DocflowState) -> str | list[Send]:
        if state.get("status") == Verdict.FAIL.value:
            return "fail"
        if not state.get("group_ids"):
            return "empty" if config.empty_output is not None else "fail"
        return [Send("summarize", {"collection_id": state["collection_id"],
                                   "collection_hash": state["collection_hash"],
                                   "group_id": gid, "example_ids": state.get("example_ids", [])})
                for gid in state["group_ids"]]

    @_node(Part.SUMMARIZE.tag, limit, summary="一組一次模型呼叫寫摘要；內容與設定沒變就沿用上次",
           label="摘要", phase="產出", reads=("collection_id", "collection_hash", "group_id", "example_ids"),
           writes={"group_outputs": "dict[str, str]"})
    async def summarize(state: DocflowState) -> dict[str, Any]:
        cid, gid = state["collection_id"], state["group_id"]
        grp = await store.group(cid, gid)
        items = await store.redacted(cid, grp.item_ids)
        wanted = set(state.get("example_ids", []))
        examples = [e for e in await store.examples(cid) if e.id in wanted]
        # 鍵用遮蔽後的文字與範例內容：換遮蔽規則或範例都要重算
        key = (state["collection_hash"], f"summarize:{gid}", config.step_version(
            "summarize", prompt.sha, settings_hash([[i.text for i in items],
                                                    [(e.id, e.source, e.summary) for e in examples]])))
        oid = f"{cid}:group:{gid}:{_fp(key)}"
        if not await _cached(store, key, oid):
            out = await config.summarizer.run(grp, items, prompt, examples)
            await store.put_output(replace(out, id=oid, collection_id=cid, level=Level.GROUP, group_id=gid, round=0))
            await store.put_step(key, oid)
        return {"group_outputs": {gid: oid}}

    @_node(Part.COMBINE.tag, limit, summary="把各組摘要合成一份", label="合併", phase="產出",
           reads=("collection_id", "collection_hash", "group_ids", "group_outputs"),
           writes={"combined_id": "str"})
    async def combine(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        outputs = [await store.output(state["group_outputs"][g]) for g in state["group_ids"]]
        context: CombineContext | None = None
        extra: list[Any] = []
        if combiner_takes_context:
            context = CombineContext(item_count=len(await store.items(cid)),
                                     group_labels=tuple([(await store.group(cid, g)).label
                                                         for g in state["group_ids"]]))
            extra = [context.item_count, list(context.group_labels)]
        key = (state["collection_hash"], "combine",
               config.step_version("combine", config.combine_budget,
                                   settings_hash([[o.text for o in outputs], *extra] if extra else [o.text for o in outputs])))
        oid = f"{cid}:combine:{_fp(key)}"
        if not await _cached(store, key, oid):
            if context is not None:
                out = await config.combiner.run(outputs, config.combine_budget, context=context)  # type: ignore[call-arg]  # 選用參數：實作宣告了才傳
            else:
                out = await config.combiner.run(outputs, config.combine_budget)
            await store.put_output(replace(out, id=oid, collection_id=cid, level=Level.COMBINE, group_id=None, round=0))
            await store.put_step(key, oid)
        return {"combined_id": oid}

    @_node(Part.EXTRACT.tag, limit, summary="依欄位定義抽值，引文對不回原文的值清空", label="抽取",
           phase="產出", reads=("collection_id", "collection_hash", "combined_id"),
           writes={"output_id": "str", "round": "int"})
    async def extract(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        combined = await store.output(state["combined_id"])
        sources = {i.id: i.text for i in await store.redacted(cid)}
        inputs: list[Any] = [combined.text, [(f.name, f.description) for f in config.schema], sorted(sources.items())]
        if extractor_takes_combined:   # 合併的欄位也是輸入：換了要重抽
            inputs.append(settings_hash(dict(combined.fields)))
        key = (state["collection_hash"], "extract", config.step_version("extract", settings_hash(inputs)))
        oid = f"{cid}:final:r0:{_fp(key)}"
        problems: list[CheckResult] = []
        if not await _cached(store, key, oid):
            if extractor_takes_combined:
                got = await config.extractor.run(combined.text, config.schema, sources,  # type: ignore[call-arg]  # 選用參數：實作宣告了才傳
                                                 combined=combined)
            else:
                got = await config.extractor.run(combined.text, config.schema, sources)
            await store.put_output(replace(combined, id=oid, level=Level.FINAL, fields=dict(got.fields),
                                     evidence=dict(got.evidence), round=0))
            if got.error:   # 解析不了的不記冪等鍵：下次重跑會再試
                problems.append(CheckResult(check_id=EXTRACT_CHECK, passed=False, reason=got.error))
            else:
                await store.put_step(key, oid)
        await store.put_checks(cid, COLLECTION_ROUND, "extract", problems)
        return {"output_id": oid, "round": 0}

    @_node(Part.RULE_CHECK.tag, limit, summary="逐條跑規則檢查，結果存 DocStore", label="規則檢查",
           phase="審稿", reads=("collection_id", "output_id", "round"))
    async def rule_check(state: DocflowState) -> dict[str, Any]:
        out = await store.output(state["output_id"])
        await store.put_checks(state["collection_id"], state["round"], "rule", [c.check(out) for c in config.rule_checks])
        return {}

    @_node(Part.JUDGE.tag, limit, summary="模型照固定步驟逐項評審，結果存 DocStore", label="模型評審",
           phase="審稿", reads=("collection_id", "output_id", "round"))
    async def judge(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        results: list[CheckResult] = []
        if config.judge is not None and config.rubric:
            source = items_text(await store.redacted(cid))[:config.judge_source_budget]
            results = await config.judge.judge(await store.output(state["output_id"]), source, config.rubric)
        await store.put_checks(cid, state["round"], "judge", results)
        return {}

    @_node(Part.AGGREGATE.tag, limit, summary="彙總這一輪的檢查結果下判定，每輪寫一筆審稿紀錄",
           label="彙總", phase="審稿", reads=("collection_id", "output_id", "round"),
           writes={"verdict": "str"})
    async def aggregate(state: DocflowState) -> dict[str, Any]:
        cid, rnd = state["collection_id"], state["round"]
        out = await store.output(state["output_id"])
        results = [*await store.checks(cid, COLLECTION_ROUND), *await store.checks(cid, rnd),
                   CheckResult(check_id=OUTPUT_CHECK, passed=bool(out.text.strip()), reason="產出是空的")]
        verdict = aggregator.decide(results, rnd)
        if verdict is Verdict.REVISE and rnd >= config.max_revisions:
            verdict = Verdict.HIGH_RISK   # 輪數上限由建構器守，不靠實作記得
        await store.put_review(cid, Review(round=rnd, output_id=out.id, results=tuple(results),
                                     verdict=verdict, score=review_score(results)))
        return {"verdict": verdict.value}

    done_node = "finalize" if config.finalize is not None else "output"

    @route_labels({"revise": "阻擋項不過、還有改寫輪數", done_node: "通過或高風險",
                   "fail": "產出本身失敗"})
    def route_after_aggregate(state: DocflowState) -> str:
        verdict = state.get("verdict")
        if verdict == Verdict.REVISE.value:
            return "revise"
        return "fail" if verdict == Verdict.FAIL.value else done_node

    @_node(Part.REVISE.tag, limit, summary="只帶不合格項與證據重寫，回到規則檢查", label="改寫",
           phase="審稿", reads=("collection_id", "output_id", "round"), writes={"output_id": "str", "round": "int"})
    async def revise(state: DocflowState) -> dict[str, Any]:
        if config.reviser is None:
            raise ValueError("彙總判定改寫，但沒有 reviser")
        cid, rnd = state["collection_id"], state["round"]
        current = await store.output(state["output_id"])
        failed = [r for r in await store.checks(cid, rnd) if not r.passed]
        new = await config.reviser.run(current, failed)
        nxt = rnd + 1
        oid = f"{cid}:final:r{nxt}:{settings_hash([current.id])[:10]}"
        await store.put_output(replace(new, id=oid, collection_id=cid, level=Level.FINAL, group_id=None, round=nxt))
        return {"output_id": oid, "round": nxt}

    def pick(reviews: list[Review]) -> Review:
        if config.select_review is None:
            pool = [r for r in reviews if r.verdict is Verdict.PASS] or reviews
            return max(pool, key=lambda r: (r.score, r.round))
        chosen = config.select_review(tuple(reviews))
        if chosen not in reviews:
            raise ValueError("select_review 回傳的不是傳入的其中一筆審稿紀錄")
        return chosen

    finalizer = config.finalize
    output_summary = ("寫 finalize 處理過的版本與審稿紀錄" if finalizer is not None else
                      "選分數最好的一版，寫產出與審稿紀錄" if config.select_review is None else
                      "用 select_review 挑一版，寫產出與審稿紀錄")
    output_reads = ("collection_id", "output_id") if finalizer is not None else ("collection_id",)

    @_node(FRAMEWORK_TAGS["output"], limit, summary=output_summary,
           label="產出", phase="收尾", reads=output_reads, writes={"status": "str", "output_id": "str"})
    async def output(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        reviews = await store.reviews(cid)
        final = reviews[-1].verdict
        # 有 finalize 時版本已在 finalize 節點挑好、處理過，id 在 state
        chosen = state["output_id"] if finalizer is not None else pick(reviews).output_id
        await store.put_result(Result(collection_id=cid, verdict=final, output_id=chosen,
                                reviews=tuple(reviews), missing=(await store.collection(cid)).missing,
                                skipped=_skipped(state) if skip_empty else ()))
        return {"status": final.value, "output_id": chosen}

    @_node(FRAMEWORK_TAGS["fail"], limit, summary="集合標 fail，寫下原因", label="標失敗", phase="收尾",
           reads=("collection_id", "error"), writes={"status": "str", "error": "str"})
    async def fail(state: DocflowState) -> dict[str, Any]:
        cid = state["collection_id"]
        reason = state.get("error") or ("沒有任何項目" if not state.get("group_ids") else "產出本身失敗")
        await store.put_result(Result(collection_id=cid, verdict=Verdict.FAIL, output_id=None,
                                reviews=tuple(await store.reviews(cid)), missing=(await store.collection(cid)).missing,
                                error=reason, skipped=_skipped(state) if skip_empty else ()))
        return {"status": Verdict.FAIL.value, "error": reason}

    combine_gates, revise_gates = config.gates_after_combine, config.gates_after_revise

    @_node(FRAMEWORK_TAGS["gate"], limit, summary="合併或改寫的產出過關卡；任一阻擋項不過就標 fail，不進抽取與評審",
           label="關卡", phase="審稿", reads=("collection_id", "combined_id", "output_id", "round"),
           writes={"status": "str", "error": "str"})
    async def gate(state: DocflowState) -> dict[str, Any]:
        # 第 0 輪只會從合併來（載入與抽取都把輪次設 0），之後的輪次只會從改寫來
        cid, rnd = state["collection_id"], state["round"]
        after_combine = rnd == 0
        target = await store.output(state["combined_id"] if after_combine else state["output_id"])
        checks = combine_gates if after_combine else revise_gates
        return await _run_gates(store, cid, rnd, checks, target, limit)

    gate_labels = {**({"extract": "合併後關卡全過"} if combine_gates else {}),
                   **({"rule_check": "改寫後關卡全過"} if revise_gates else {}),
                   "fail": "關卡有阻擋項不過"}

    @route_labels(gate_labels)
    def route_after_gate(state: DocflowState) -> str:
        if state.get("status") == Verdict.FAIL.value:
            return "fail"
        return "extract" if state["round"] == 0 else "rule_check"

    empty_output = config.empty_output

    @_node(FRAMEWORK_TAGS["empty"], limit, summary="沒有任何組：寫固定產出，不呼叫模型，判定 PASS",
           label="空集合產出", phase="收尾", reads=("collection_id", "skipped"),
           writes={"status": "str", "output_id": "str"})
    async def empty(state: DocflowState) -> dict[str, Any]:
        if empty_output is None:
            raise ValueError("沒有 empty_output 卻走到空集合產出")
        cid = state["collection_id"]
        collection = await _redacted_collection(store, cid)
        oid = f"{cid}:empty"
        await store.put_output(replace(empty_output(collection), id=oid, collection_id=cid, level=Level.FINAL,
                                       group_id=None, round=0))
        await store.put_result(Result(collection_id=cid, verdict=Verdict.PASS, output_id=oid,
                                      missing=collection.missing, skipped=_skipped(state) if skip_empty else ()))
        return {"status": Verdict.PASS.value, "output_id": oid}

    finalize_gates = config.gates_after_finalize

    @_node(FRAMEWORK_TAGS["finalize"], limit, summary="挑定版本後再處理一次，處理後過關卡；不過就標 fail",
           label="定稿處理", phase="收尾", reads=("collection_id",),
           writes={"output_id": "str", "status": "str", "error": "str"})
    async def finalize(state: DocflowState) -> dict[str, Any]:
        if finalizer is None:
            raise ValueError("沒有 finalize 卻走到定稿處理")
        cid = state["collection_id"]
        best = pick(await store.reviews(cid))
        current = await store.output(best.output_id)
        new = await finalizer.run(current, best)
        # 每次重跑都處理一次，不沿用；id 帶實作類別名，換了 finalizer 不會蓋到別的實作的產出
        oid = f"{cid}:final:fin:{settings_hash([current.id, type(finalizer).__name__])[:10]}"
        stored = replace(new, id=oid, collection_id=cid, level=Level.FINAL, group_id=None, round=current.round)
        await store.put_output(stored)
        blocked = await _run_gates(store, cid, FINALIZE_ROUND, finalize_gates, stored, limit)
        return blocked or {"output_id": oid}

    @route_labels({"output": "處理後關卡全過", "fail": "處理後關卡有阻擋項不過"})
    def route_after_finalize(state: DocflowState) -> str:
        return "fail" if state.get("status") == Verdict.FAIL.value else "output"

    # 沒設定的設定點不加節點：圖與沒有這些設定時相同，graphdoc 對同一份設定穩定
    has_gate = bool(combine_gates or revise_gates)
    nodes = [load, redact, group, select_examples, *([empty] if empty_output is not None else []),
             summarize, combine, *([gate] if has_gate else []), extract, rule_check, judge, aggregate, revise,
             *([finalize] if finalizer is not None else []), output, fail]
    g = StateGraph(DocflowState)
    for fn in nodes:
        g.add_node(fn.__name__, fn)
    g.add_edge(START, "load")
    g.add_edge("load", "redact")
    g.add_conditional_edges("redact", route_after_redact, {"group": "group", "fail": "fail"})
    g.add_edge("group", "select_examples")
    g.add_conditional_edges("select_examples", fan_out,
                            ["summarize", *(["empty"] if empty_output is not None else []), "fail"])
    g.add_edge("summarize", "combine")
    g.add_edge("combine", "gate" if combine_gates else "extract")
    if has_gate:
        g.add_conditional_edges("gate", route_after_gate, list(gate_labels))
    g.add_edge("extract", "rule_check")
    g.add_edge("rule_check", "judge")
    g.add_edge("judge", "aggregate")
    g.add_conditional_edges("aggregate", route_after_aggregate,
                            {"revise": "revise", done_node: done_node, "fail": "fail"})
    g.add_edge("revise", "gate" if revise_gates else "rule_check")
    if finalizer is not None:
        g.add_conditional_edges("finalize", route_after_finalize, {"output": "output", "fail": "fail"})
    if empty_output is not None:
        g.add_edge("empty", END)
    g.add_edge("output", END)
    g.add_edge("fail", END)
    return g.compile(checkpointer=checkpointer, name="docflow")


def _accepts(method: Callable[..., Any], name: str) -> bool:
    """實作的方法有沒有具名宣告這個參數。選用參數只傳給宣告了的實作，既有實作不必改。

    `**kwargs` 不算：轉發給內層實作的包裝器、`AsyncMock` 都收 `**kwargs`，傳了會讓內層炸掉或改變冪等鍵。
    """
    try:
        params = inspect.signature(method).parameters
    except (TypeError, ValueError):   # 取不到簽名（C 實作等）：當作沒有，照舊呼叫
        return False
    param = params.get(name)
    return param is not None and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                                inspect.Parameter.KEYWORD_ONLY)


def _redact_with_retries(redactor: Redactor, item: Item, retries: int) -> Item:
    """遮蔽一件；丟例外就再試，共試 `retries + 1` 次，最後一次的例外往上丟。"""
    for _ in range(retries):
        try:
            return redactor.redact(item)
        except Exception:  # noqa: BLE001, S112 — 項目給的遮蔽丟什麼都重試；次數用完時最後一次的例外照常往上丟
            continue
    return redactor.redact(item)


async def _redacted_collection(store: DocStore, cid: str) -> Collection:
    """集合的 meta 加遮蔽後的項目（略過的不在內），不帶附件：交給項目實作時不會帶出原文。"""
    return replace(await store.collection(cid), items=tuple(await store.redacted(cid)), attachments=())


def _skipped(state: DocflowState) -> tuple[Skipped, ...]:
    return tuple(Skipped(item_id=i, reason=r) for i, r in sorted((state.get("skipped") or {}).items()))


async def _run_gates(store: DocStore, cid: str, rnd: int, checks: tuple[RuleCheck, ...], target: Output,
                     limit: int) -> dict[str, Any]:
    """跑關卡並存結果；有阻擋項不過回標失敗的 state 更新，全過回空 dict。"""
    results = [c.check(target) for c in checks]
    await store.put_checks(cid, rnd, "gate", results)
    blocked = [r for r in results if r.blocking and not r.passed]
    if not blocked:
        return {}
    reason = "關卡不過：" + "；".join(f"{r.check_id}：{r.reason}" if r.reason else r.check_id for r in blocked)
    return _failed(reason[:limit])   # 原因是項目檢查寫的，可能很長：截到 state 上限


def _redact_text(redactor: Redactor, example: Example, part: str, text: str) -> str:
    probe = Item(id=f"{example.id}:{part}", collection_id=example.collection_id, seq=0, text=text)
    return redactor.redact(probe).text


async def _cached(store: DocStore, key: tuple[str, str, str], oid: str) -> bool:
    """這把鍵上次寫的就是這個 id，而且產出還在。id 帶鍵的指紋，別的鍵寫不到它。"""
    if await store.step(key) != oid:
        return False
    try:
        await store.output(oid)
    except KeyError:
        return False
    return True


# ── 外層圖（實驗）──────────────────────────────────────


def _read_dataset(path: Path) -> dict[str, Any]:
    return load_cases(resolve_latest_cases_path(path) if path.is_dir() else path)


def _merge_case_ids(left: list[str] | None, right: list[str] | None) -> list[str]:
    return list(dict.fromkeys([*(left or []), *(right or [])]))


class ExperimentState(TypedDict, total=False):
    dataset_path: str
    dataset_version: str
    dataset_hash: str
    case_ids: list[str]
    compared_ids: Annotated[list[str], _merge_case_ids]
    run_tag: str
    total: int
    passed: int
    report_path: str


def build_experiment_graph(config: DocflowConfig, store: DocStore, *, report_dir: Path | None = None,
                           checkpointer: BaseCheckpointSaver | None = None,
                           now: Callable[[], datetime] | None = None) -> CompiledStateGraph:
    """組外層圖。資料集是 `dev.eval` 的案例檔（`cases.v{n}.json`），每筆案例：

        {"id": "c1", "input": {"source": <給 Loader 的 source>, "collection_id": "<集合 id>"},
         "expected_output": {"fields": {...}, "verdict": "pass"}, "metadata": {"title": "..."}}

    `dataset_path` 給目錄時挑版本號最大的那份。給了 `report_dir` 就把報告寫成
    `<run_tag>.json`（`dev.eval.harness.write_report`）。
    """
    inner = build_inner_graph(replace(config, eval_mode=True), store)
    reference = config.reference_check or FieldMatch()
    limit = config.max_state_chars
    clock = now or (lambda: datetime.now(UTC))

    @_node(FRAMEWORK_TAGS["dataset"], limit, summary="讀帶版本的資料集，案例存 DocStore",
           label="讀資料集", phase="實驗", reads=("dataset_path",), state_type=ExperimentState,
           writes={"dataset_version": "str", "dataset_hash": "str", "case_ids": "list[str]"})
    async def dataset(state: ExperimentState) -> dict[str, Any]:
        data = await asyncio.to_thread(_read_dataset, Path(state["dataset_path"]))
        for case in data["items"]:
            await store.put_case(case)
        return {"dataset_version": str(data.get("version", "")), "dataset_hash": canonical_hash(data)[:16],
                "case_ids": [str(c["id"]) for c in data["items"]]}

    @route_labels({"run": "每筆案例平行跑內層圖", "experiment": "資料集是空的"})
    async def fan_out_cases(state: ExperimentState) -> str | list[Send]:
        if not state["case_ids"]:
            return "experiment"
        sends = []
        for cid in state["case_ids"]:
            source = str((await store.case(cid))["input"]["source"])
            check_state_strings(source, limit, where=f"case {cid}.input.source")
            sends.append(Send("run", {"source": source}))
        return sends

    @_node(Part.EXPERIMENT.tag, limit, summary="逐筆案例對參考答案逐項判定", label="對照參考答案",
           phase="實驗", reads=("case_ids",), state_type=ExperimentState, writes={"compared_ids": "list[str]"})
    async def experiment(state: ExperimentState) -> dict[str, Any]:
        for case_id in state["case_ids"]:
            case = await store.case(case_id)
            cid = str(case["input"]["collection_id"])
            result = await store.result(cid) or Result(collection_id=cid, verdict=Verdict.FAIL, output_id=None,
                                                 error="內層圖沒有寫出結果")
            out = await store.output(result.output_id) if result.output_id else None
            await store.put_checks(f"case:{case_id}", 0, "reference",
                             reference.compare(result, out, case.get("expected_output") or {}))
        return {"compared_ids": list(state["case_ids"])}

    @_node(FRAMEWORK_TAGS["report"], limit, summary="彙整成 dev.eval 形狀的報告", label="彙整報告",
           phase="實驗", reads=("case_ids", "dataset_version", "dataset_hash"), state_type=ExperimentState,
           writes={"run_tag": "str", "total": "int", "passed": "int", "report_path": "str"})
    async def report(state: ExperimentState) -> dict[str, Any]:
        rows = []
        for case_id in state["case_ids"]:
            case = await store.case(case_id)
            cid = str(case["input"]["collection_id"])
            checks = await store.checks(f"case:{case_id}", 0)
            result = await store.result(cid)
            rows.append({
                "id": case_id, "title": (case.get("metadata") or {}).get("title"),
                "collection_id": cid, "verdict": result.verdict.value if result else Verdict.FAIL.value,
                "passed": bool(checks) and all(c.passed for c in checks),
                "checks": [{"id": c.check_id, "passed": c.passed, "reason": c.reason} for c in checks],
            })
        run_at = clock()
        sha = await asyncio.to_thread(git_short_sha)
        tag = build_run_tag(cases_version=state.get("dataset_version") or "v0", extractor_tag="docflow",
                            git_sha=sha, now=run_at)
        passed = sum(1 for r in rows if r["passed"])
        body = {"run_at": run_at.isoformat(), "cases_version": state.get("dataset_version"),
                "dataset_hash": state.get("dataset_hash"),
                "summary": {"total": len(rows), "passed": passed, "failed": len(rows) - passed},
                "results": rows}
        await store.put_report(tag, body)
        path = ""
        if report_dir is not None:
            target = report_dir / f"{tag}.json"
            await asyncio.to_thread(write_report, body, target)
            path = str(target)
        return {"run_tag": tag, "total": len(rows), "passed": passed, "report_path": path}

    g = StateGraph(ExperimentState)
    g.add_node("dataset", dataset)
    g.add_node("run", inner)
    g.add_node("experiment", experiment)
    g.add_node("report", report)
    g.add_edge(START, "dataset")
    g.add_conditional_edges("dataset", fan_out_cases, ["run", "experiment"])
    g.add_edge("run", "experiment")
    g.add_edge("experiment", "report")
    g.add_edge("report", END)
    compiled = g.compile(checkpointer=checkpointer, name="docflow_experiment")
    return compiled
