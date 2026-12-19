"""印證檔 → markdown。結構與印證兩欄並列：只有一欄是綠的看得出不是綠。"""
from __future__ import annotations

from types import MappingProxyType
from typing import Any

from dev.graphdoc.text import NONE, STRUCTURE_LABELS, UNVERIFIABLE_LABELS, checkpoint_name, table

HEADER = "<!-- 由 graphdoc-evidence 從測試與評估的結果檔產生，請勿手動編輯 -->"
_STATUS = MappingProxyType({
    "verified": "✅ 已印證", "failed": "❌ 失敗", "unverified": "⚠️ 沒有印證", "unverifiable": "⚠️ 無法印證",
})
METHOD_LABELS = MappingProxyType({"black_box": "黑箱測試", "code_check": "程式檢查", "eval": "評估"})


def _status(item: dict[str, Any]) -> str:
    if item["stale"]:
        return "⚠️ 已印證，過期" if item["status"] == "verified" else f"{_STATUS[item['status']]}，過期"
    if item["status"] == "unverifiable":
        why = item["unverifiable"]
        return f"{_STATUS['unverifiable']}（{UNVERIFIABLE_LABELS[why['category']]}：{why['reason']}）"
    return _STATUS[item["status"]]


def _green(item: dict[str, Any]) -> bool:
    return item["structure"] == "wired" and item["status"] == "verified" and not item["stale"]


def _rank(item: dict[str, Any]) -> int:
    """紅的最前，再來是要處理的，再來是刻意不做，兩欄都綠的最後。"""
    if item["status"] == "failed" or item["structure"] == "missing":
        return 0
    if _green(item):
        return 3
    return 2 if item["structure"] == "not_applicable" else 1


def _short(commit: str | None) -> str:
    if commit is None:
        return "不明"
    sha, dash, dirty = commit.partition("-")
    return f"`{sha[:8]}{dash}{dirty}`"


def render_evidence(evidence: dict[str, Any]) -> str:
    items = evidence["items"]
    hollow = [i for i in items if i["structure"] == "wired" and i["status"] == "unverified"]
    now = f"`{evidence['inputs_fingerprint']}`" if evidence["inputs_fingerprint"] else "facts 沒有，只比 commit"
    rows: list[tuple[object, ...]] = []
    for i in sorted(items, key=_rank):
        last = i["latest"]
        methods = "、".join(METHOD_LABELS[m] for m in METHOD_LABELS if any(r["method"] == m for r in i["results"]))
        rows.append((checkpoint_name(i["checkpoint"]), STRUCTURE_LABELS[i["structure"]], _status(i), methods,
                     _short(last["commit"]) if last else NONE, last["date"] if last else NONE))
    out = [HEADER, "", f"# {evidence['title']}：檢查點印證", "",
           f"比對的 commit：{_short(evidence['commit'])}，agent 輸入指紋：{now}。設計與結構的依據在 `{evidence['slug']}.md`。", "",
           f"{len(items)} 個檢查點：兩欄都綠 {sum(map(_green, items))}、有接上但沒有印證 {len(hollow)}、"
           f"印證失敗 {sum(i['status'] == 'failed' for i in items)}、過期 {sum(i['stale'] for i in items)}。", "",
           "## 檢查點", "",
           *table(["檢查點", "有沒有做（結構）", "做對沒有（印證）", "印證方式", "最近一次的 commit", "日期"], rows),
           "", "## 印證的案例", ""]
    cases = [(checkpoint_name(i["checkpoint"]), METHOD_LABELS[r["method"]], f"`{r['source']}`", f"`{r['case']}`",
              "通過" if r["passed"] else "沒過", _short(r["commit"]) + ("（過期）" if r["stale"] else ""), r["date"])
             for i in items for r in i["results"]]
    out += table(["檢查點", "方式", "結果檔", "案例", "結果", "commit", "日期"], cases) if cases else ["沒有任何結果。"]
    return "\n".join(out) + "\n"
