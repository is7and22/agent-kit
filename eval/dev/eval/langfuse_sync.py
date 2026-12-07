"""`push` / `pull` / `check_drift`：評估集與 Langfuse dataset 之間的同步。

選用安裝：需要 `dev-eval[langfuse]`。Langfuse client 由呼叫端建好傳進來，這裡不讀
環境變數、不自己建 client。

git 是權威，Langfuse 只是標註工作台。答案只活在服務裡的話，評估不可重現、不能在
PR 審。往返流程：

    出題 ──push──→ Langfuse ──人工標註──→ Langfuse ──pull──→ 跑評估

`pull` 只覆寫答案（`expected_output`、`metadata`），`push` 寫整筆；不做雙向合併。

## 為什麼不直接用官方 CLI

官方 CLI 提供的是傳輸（逐筆建 item），這裡的合流政策（只覆寫答案、不動 `input`、
寫回前 canonical 化、記 push 時的 git 位置當漂移基準）不論走哪一條都得自己寫。
官方 experiment 流程把結果壓成一個分數，也不能取代 comparator 的多重結構化斷言。

## `check_drift()` 回報三個方向

| 欄位 | 意思 | 補救 |
|---|---|---|
| `content_mismatched_ids` | 兩邊都有，內容不同 | 依方向判斷（見下） |
| `local_only_ids` | git 有、Langfuse 沒有 | push |
| `remote_only_ids` | Langfuse 有、git 沒有 | 人工判斷：有人繞過 git 在介面建了案例 |

三個方向放在同一個函式回報，不拆成多個檢查：拆開就會有人只呼叫其中一個，同一種
疏漏只是換成「忘了呼叫哪個」。比對用 `canonical_hash()`，不用 dataset 的更新時間
戳：單獨編輯一筆 item 不一定會更新那個時間戳。

內容不同時，拿「上次 push 時的 git 版本」（記在 dataset metadata）當基準判斷方向：
Langfuse 等於基準而 git 已不同是 git 往前走、可 push；git 等於基準而 Langfuse 不同
是有人在介面改過、要先 pull；兩邊都不同就停下人工處理。

## 其他

- Langfuse 的 item id 在整個 project 唯一，不只在 dataset 內唯一。要另開 dataset
  驗證往返時，item id 要加前綴（例 `VERIFY-C-001`），否則會 409。
- `review_status` 逐筆存在 item 的 metadata：標註是逐筆進行的，檔案層級表達不出
  「18 筆裡有 5 筆有裁定」。
- `dataset_name` 沒有預設值，由呼叫端提供。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from langfuse import Langfuse
except ImportError as e:  # 選用相依：只有這個模組需要 langfuse
    raise ImportError(
        "dev.eval.langfuse_sync 需要 langfuse，請安裝 dev-eval[langfuse]"
    ) from e

from dev.eval.canonicalize import canonical_hash, canonicalize
from dev.eval.cases import load_cases


class InputDivergedError(RuntimeError):
    """`pull()` 發現 Langfuse 上某些 item 的 `input` 與本地（git）不同。

    `input`（尤其 `turns` 的順序）是出題時定的，標註流程不該動到；不同就代表資料
    損壞或有人繞過 git 改了題目。此時把 Langfuse 的 `expected_output` 寫回來，
    等於把一份答案配到一個已經被改過的題目上——所以整批中止、不寫任何檔。
    """

    def __init__(self, item_ids: list[str]):
        self.item_ids = item_ids
        super().__init__(
            f"{len(item_ids)} 筆的 input 與本地不同（{', '.join(item_ids)}），已中止 pull、未寫入任何檔。"
            "input 不該被標註流程改動，請先人工判斷是資料損壞還是有人繞過 git 改了題目。"
        )


class UncommittedCasesError(RuntimeError):
    """push 時案例檔有未 commit 的變更。「上次 push 的 git 版本」會對不上實際推上去的
    內容，漂移方向就無從判斷。git 是權威：先 commit 再 push。"""


# dataset metadata 裡記「上次 push 的 git 位置」的鍵。記在 Langfuse、不記在本地
# 案例檔：記在本地的話，每次 push 都會產生一個只改雜湊的 git 變更。
_META_COMMIT = "pushed_git_commit"
_META_PATH = "pushed_cases_path"


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _git_location(cases_path: Path) -> tuple[str, str]:
    """(HEAD commit, 案例檔相對 repo 根的路徑)。案例檔有未 commit 的變更就拒絕。"""
    top = Path(_git(cases_path.parent, "rev-parse", "--show-toplevel"))
    rel = cases_path.resolve().relative_to(top.resolve()).as_posix()
    if _git(top, "status", "--porcelain", "--", rel):
        raise UncommittedCasesError(f"{rel} 有未 commit 的變更——先 commit 再 push")
    return _git(top, "rev-parse", "HEAD"), rel


def _items_at_commit(cases_path: Path, commit: str, rel: str) -> dict[str, dict] | None:
    """上次 push 時的案例內容（依 id）。讀不到（commit 不存在、檔案被搬走）回 None。"""
    try:
        raw = _git(cases_path.parent, "show", f"{commit}:{rel}")
    except subprocess.CalledProcessError:
        return None
    return {item["id"]: item for item in json.loads(raw)["items"]}


def _content(item: Any) -> dict:
    """比對用的內容：input＋expected_output＋metadata（本地 dict 或 Langfuse item 都吃）"""
    if isinstance(item, dict):
        return {"input": item.get("input"), "expected_output": item.get("expected_output"),
                "metadata": item.get("metadata")}
    return {"input": item.input, "expected_output": item.expected_output, "metadata": item.metadata}


def push(cases_path: Path, *, client: Langfuse, dataset_name: str) -> dict:
    """讀本地 JSON，建 Langfuse dataset items。

    冪等：`create_dataset_item` 帶 `id=` 時，同一個 id 再送一次是更新不是新增，
    所以拿案例的 `id` 當 Langfuse item id，重跑 push 不會堆出重複項目。"""
    commit, rel = _git_location(cases_path)  # 有未 commit 的變更就在碰 Langfuse 前擋下
    lf = client
    data = load_cases(cases_path)
    description = f"{data['capability']} v{data['version']}"

    lf.create_dataset(name=dataset_name, description=description)

    pushed = []
    for item in data["items"]:
        lf.create_dataset_item(
            dataset_name=dataset_name,
            id=item["id"],
            input=item["input"],
            expected_output=item["expected_output"],
            metadata=item["metadata"],
            source_trace_id=item.get("source_trace_id"),
        )
        pushed.append(item["id"])

    # 全部 item 推完才記 git 位置：中途失敗時 metadata 仍指向上一次完整的 push，
    # check_drift 的方向判斷不會拿半套的版本當基準
    lf.create_dataset(name=dataset_name, description=description,
                      metadata={_META_COMMIT: commit, _META_PATH: rel})

    dataset = lf.get_dataset(dataset_name)
    return {
        "dataset_name": dataset_name,
        "pushed_items": pushed,
        "pushed_git_commit": commit,
        "dataset_version": dataset.updated_at.isoformat(),
    }


def pull(
    cases_path: Path, *, client: Langfuse, dataset_name: str, out_path: Path | None = None,
) -> dict:
    """抓回 Langfuse 上標註過的 items，寫回本地 JSON，記下 dataset version。

    只覆寫 `expected_output`、`metadata`（含逐筆 `review_status`）。`input` 不從
    Langfuse 覆寫：題目是出題時定的，標註者改的是答案，不是題目。

    寫回前先 canonical 化：SDK 不保證保留 push 時的 key 與 list 順序，不處理的話
    `git diff` 會混進大量順序雜訊。

    任何一筆的 `input` 與本地不同就整批中止、不寫檔（`InputDivergedError`）。
    不做「跳過那筆、其他照寫」：部分寫入的案例檔更難審。"""
    lf = client
    dataset = lf.get_dataset(dataset_name)

    data = load_cases(cases_path)
    by_id = {item["id"]: item for item in data["items"]}

    # 先整批比對 input，任何一筆不同就中止、不寫檔，避免答案被配到改過的題目上
    remote_items = list(dataset.items)
    diverged = [
        lf_item.id for lf_item in remote_items
        if lf_item.id in by_id
        and canonical_hash(by_id[lf_item.id].get("input")) != canonical_hash(lf_item.input)
    ]
    if diverged:
        raise InputDivergedError(diverged)

    pulled = []
    for lf_item in remote_items:
        local = by_id.get(lf_item.id)
        if local is None:
            continue  # Langfuse 有、本地沒有的 item 由 check_drift 回報，pull 不處理
        local["expected_output"] = canonicalize(lf_item.expected_output)
        local["metadata"] = canonicalize(lf_item.metadata)
        pulled.append(lf_item.id)

    data["sync"]["langfuse_dataset_version"] = dataset.updated_at.isoformat()
    data["sync"]["last_pulled_at"] = datetime.now(UTC).isoformat()

    out_path = out_path or cases_path
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "dataset_name": dataset_name,
        "pulled_items": pulled,
        "dataset_version": data["sync"]["langfuse_dataset_version"],
        "written_to": str(out_path),
    }


@dataclass
class DriftReport:
    """`check_drift()` 的回傳形狀，三個方向各一個欄位，見模組 docstring。
    `ok=True` 代表三個方向都乾淨。"""

    ok: bool
    content_mismatched_ids: list[str] = field(default_factory=list)
    input_corrupted_ids: list[str] = field(default_factory=list)
    local_only_ids: list[str] = field(default_factory=list)
    remote_only_ids: list[str] = field(default_factory=list)
    # ── content_mismatched_ids 的方向 ──────────────────────────────────────
    # 基準是「上次 push 時的 git 版本」（記在 Langfuse dataset metadata）：
    #   Langfuse == 基準、git 已不同  → git 往前走，**可 push**
    #   Langfuse != 基準、git == 基準 → 有人在介面改過，**先 pull**
    #   兩邊都 != 基準              → 兩邊都改了，**停下人工處理**
    # 沒有基準（舊 dataset、commit 已不存在）的歸 direction_unknown，照舊當成要人工看
    git_ahead_ids: list[str] = field(default_factory=list)
    remote_edited_ids: list[str] = field(default_factory=list)
    both_changed_ids: list[str] = field(default_factory=list)
    direction_unknown_ids: list[str] = field(default_factory=list)


def check_drift(cases_path: Path, *, client: Langfuse, dataset_name: str) -> DriftReport:
    """CI 用：本地 `cases_path` 與 Langfuse 現況是否同步，見模組 docstring。

    - `content_mismatched_ids`：兩邊都有，內容雜湊對不上。
    - `input_corrupted_ids`：上一項的子集，`input` 本身不同。`pull()` 從不覆寫
      `input`，正常標註也不會動它，這幾乎必然是資料損壞。
    - `local_only_ids`：git 有、Langfuse 沒有，忘了 push。
    - `remote_only_ids`：Langfuse 有、git 沒有，要人工判斷。
    """
    lf = client
    dataset = lf.get_dataset(dataset_name)
    data = load_cases(cases_path)
    by_id = {item["id"]: item for item in data["items"]}

    content_mismatched: list[str] = []
    input_corrupted: list[str] = []
    remote_only: list[str] = []
    remote_ids_seen: set[str] = set()

    for lf_item in dataset.items:
        remote_ids_seen.add(lf_item.id)
        local = by_id.get(lf_item.id)
        if local is None:
            remote_only.append(lf_item.id)
            continue
        if canonical_hash(local.get("input")) != canonical_hash(lf_item.input):
            content_mismatched.append(lf_item.id)
            input_corrupted.append(lf_item.id)
            continue
        local_hash = canonical_hash({
            "expected_output": local["expected_output"], "metadata": local["metadata"],
        })
        remote_hash = canonical_hash({
            "expected_output": lf_item.expected_output, "metadata": lf_item.metadata,
        })
        if local_hash != remote_hash:
            content_mismatched.append(lf_item.id)

    local_only = [item_id for item_id in by_id if item_id not in remote_ids_seen]

    # 方向：拿上次 push 時的 git 版本當基準，逐筆判斷是哪一邊改的
    meta = getattr(dataset, "metadata", None) or {}  # 動態取值：Langfuse SDK 版本間不一定有這個屬性
    base = None
    if meta.get(_META_COMMIT) and meta.get(_META_PATH):
        base = _items_at_commit(cases_path, meta[_META_COMMIT], meta[_META_PATH])
    remote_by_id = {it.id: it for it in dataset.items}

    git_ahead: list[str] = []
    remote_edited: list[str] = []
    both_changed: list[str] = []
    unknown: list[str] = []
    for item_id in content_mismatched:
        base_item = (base or {}).get(item_id)
        if base_item is None:
            unknown.append(item_id)
            continue
        base_hash = canonical_hash(_content(base_item))
        remote_same = canonical_hash(_content(remote_by_id[item_id])) == base_hash
        local_same = canonical_hash(_content(by_id[item_id])) == base_hash
        if remote_same and not local_same:
            git_ahead.append(item_id)
        elif local_same and not remote_same:
            remote_edited.append(item_id)
        else:
            both_changed.append(item_id)

    ok = not (content_mismatched or local_only or remote_only)
    return DriftReport(
        ok=ok,
        content_mismatched_ids=content_mismatched,
        input_corrupted_ids=input_corrupted,
        local_only_ids=local_only,
        remote_only_ids=remote_only,
        git_ahead_ids=git_ahead,
        remote_edited_ids=remote_edited,
        both_changed_ids=both_changed,
        direction_unknown_ids=unknown,
    )


def main(client: Langfuse, argv: list[str] | None = None) -> None:
    """CLI 入口。`--cases`、`--dataset` 都必填，這支模組不知道任何預設值。

    呼叫端寫一支薄腳本：建好 Langfuse client（金鑰從哪裡來由呼叫端決定）、提供預設
    路徑，再呼叫 `main(client)`。
    """
    parser = argparse.ArgumentParser(description="評估集與 Langfuse dataset 的同步")
    sub = parser.add_subparsers(dest="command", required=True)

    p_push = sub.add_parser("push", help="讀本地 JSON，建 Langfuse dataset items")
    p_push.add_argument("--cases", type=Path, required=True)
    p_push.add_argument("--dataset", required=True)

    p_pull = sub.add_parser("pull", help="抓回標註後的 items，寫回本地 JSON")
    p_pull.add_argument("--cases", type=Path, required=True)
    p_pull.add_argument("--dataset", required=True)
    p_pull.add_argument("--out", type=Path, default=None)

    p_check = sub.add_parser("check-drift", help="CI：比對本地版本與 Langfuse 現況")
    p_check.add_argument("--cases", type=Path, required=True)
    p_check.add_argument("--dataset", required=True)

    args = parser.parse_args(argv)

    if args.command == "push":
        result = push(args.cases, client=client, dataset_name=args.dataset)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "pull":
        result = pull(args.cases, client=client, dataset_name=args.dataset, out_path=args.out)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "check-drift":
        report = check_drift(args.cases, client=client, dataset_name=args.dataset)
        if report.ok:
            print("OK：無漂移")
        else:
            _print_drift(report)
        sys.exit(0 if report.ok else 1)


def _print_drift(report: DriftReport) -> None:
    if report.content_mismatched_ids:
        print(
            f"內容不符：{len(report.content_mismatched_ids)} 筆兩邊都有但內容不同 | "
            f"ids={report.content_mismatched_ids}；"
            f"可 push={report.git_ahead_ids}、先 pull={report.remote_edited_ids}、"
            f"兩邊都改={report.both_changed_ids}、方向不明={report.direction_unknown_ids}",
            file=sys.stderr,
        )
    if report.input_corrupted_ids:
        print(
            f"其中 {len(report.input_corrupted_ids)} 筆連 input 都不同。pull() 從不覆寫 input，"
            f"這幾乎必然是資料損壞（例如 turns 順序被打亂），需要人工檢查 | "
            f"ids={report.input_corrupted_ids}",
            file=sys.stderr,
        )
    if report.local_only_ids:
        print(
            f"忘了 push：{len(report.local_only_ids)} 筆 git 有、Langfuse 沒有 | "
            f"ids={report.local_only_ids}",
            file=sys.stderr,
        )
    if report.remote_only_ids:
        print(
            f"需要人工判斷：{len(report.remote_only_ids)} 筆 Langfuse 有、git 沒有。"
            f"可能有人繞過 git 在介面建了案例，不能自動決定要 push 覆蓋還是拉回來 | "
            f"ids={report.remote_only_ids}",
            file=sys.stderr,
        )
