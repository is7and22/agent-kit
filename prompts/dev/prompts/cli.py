"""命令列：`dev-prompts check | eval <名稱> | accept <名稱>`。

全部非互動：pre-push hook 與執行 session 都沒有終端可以回答問題，用 `input()` 會卡住
或直接被當成拒絕。

| 命令 | 寫鎖檔 | 結束碼 |
|---|---|---|
| `check` | 不寫 | 0 一致；1 不一致 |
| `check --pre-push` | 不寫 | 推的不是主幹 0；其餘同 `check`，比的是要推上去的 commit |
| `eval <名稱>` | 寫，`評估過` 或 `評估不過` | 0 評估過；1 評估不過（鎖檔照寫，提交不擋） |
| `accept <名稱>` | 寫，`未評估` | 0 寫了；1 被 `DEV_PROMPTS_ACCEPT=deny` 拒絕 |

`eval` 跑設定檔登記的指令，傳給它的環境變數：

| 變數 | 內容 |
|---|---|
| `DEV_PROMPTS_NAME` | 提示詞名稱 |
| `DEV_PROMPTS_SHA` | 提示詞指紋；`dev.eval.run_tag.build_run_tag(prompt_sha=…)` 用它 |
| `DEV_PROMPTS_RUN_TAG` | 預設的 run tag，評估指令可以照用 |
| `DEV_PROMPTS_RESULT` | 一個檔案路徑。評估指令可以寫 `{"passed": 18, "total": 20, "run_tag": "…"}`，鎖檔照記；沒寫就只記結束碼 |
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from dev.prompts.lock import (
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_UNEVALUATED,
    LockEntry,
    LockFileError,
    dump_lock,
    parse_lock,
)
from dev.prompts.project import (
    CONFIG_NAME,
    GitRefSource,
    Mismatch,
    Settings,
    SettingsError,
    WorktreeSource,
    collect,
    compare,
    load_settings,
)

ACCEPT_ENV = "DEV_PROMPTS_ACCEPT"
DENY_MESSAGE = "直接更新要人決定，回報協調"


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_short_sha(root: Path) -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root,
                             capture_output=True, text=True, timeout=5, check=True)
        return out.stdout.strip() or "nogit"
    except (subprocess.SubprocessError, OSError):
        return "nogit"


def default_run_tag(name: str, sha: str, *, git_sha: str, now: datetime) -> str:
    """跟 `dev.eval.run_tag.build_run_tag` 同形：時間到秒、commit 短 sha，再加 `p<指紋>`。"""
    return f"{name}_{now.strftime('%Y-%m-%dT%H%M%SZ')}_{git_sha}_p{sha}"


def _command_prefix(config_arg: str | None) -> str:
    return "dev-prompts" + (f" --config {config_arg}" if config_arg else "")


def _report(mismatches: list[Mismatch], settings: Settings, prefix: str) -> None:
    out = sys.stderr
    print(f"提示詞跟鎖檔（{settings.lock}）對不上：", file=out)
    for m in mismatches:
        print(f"  - {m.describe()}", file=out)
    print("二選一（直接更新要人決定），做完把鎖檔提交再推：", file=out)
    for m in mismatches:
        print(f"  跑評估：{prefix} eval {m.name}", file=out)
        print(f"  直接更新（記為未評估）：{prefix} accept {m.name}", file=out)


def _is_main(remote_branch: str, main: str) -> bool:
    return remote_branch in (main, f"refs/heads/{main}")


def cmd_check(settings: Settings, args: argparse.Namespace) -> int:
    prefix = _command_prefix(args.config)
    ref = args.ref
    if args.pre_push:
        # pre-commit 框架給的是遠端 ref（`git push origin HEAD:main` 時是 refs/heads/main），
        # 不看本地分支名：從別的分支推到主幹也要檢查
        remote = os.environ.get("PRE_COMMIT_REMOTE_BRANCH")
        if remote is None:
            print("沒有 PRE_COMMIT_REMOTE_BRANCH（不是經 pre-commit 的 pre-push 觸發），照推主幹檢查",
                  file=sys.stderr)
        elif not _is_main(remote, settings.main_branch):
            print(f"推到 {remote}，不是 {settings.main_branch}，不檢查提示詞")
            return 0
        # pre-commit 判成 all_files（例：推的 commit 跟遠端沒有共同祖先）時不給 TO_REF，
        # 也不暫存未提交的改動；這時比 HEAD，不比工作目錄，免得「accept 了沒提交」誤綠
        elif not ref:
            ref = os.environ.get("PRE_COMMIT_TO_REF") or "HEAD"
    source = GitRefSource(settings.root, ref) if ref else WorktreeSource(settings.root)
    mismatches = compare(settings, source)
    if not mismatches:
        print(f"提示詞跟鎖檔一致（{len(collect(settings, source))} 支）")
        return 0
    _report(mismatches, settings, prefix)
    # 經 pre-commit 觸發時，沒提交的改動已被它暫存起來，工作目錄跟 commit 一樣，這行不會出現；
    # 手動 `check --ref` 時才有用。主訊息已經提醒「把鎖檔提交再推」
    if ref and not compare(settings, WorktreeSource(settings.root)):
        print(f"工作目錄是一致的：鎖檔或提示詞改了還沒提交。把 {settings.lock} 提交再推", file=sys.stderr)
    return 1


def _load_lock(settings: Settings) -> dict[str, LockEntry]:
    path = settings.lock_path
    return parse_lock(path.read_text(encoding="utf-8") if path.is_file() else None)


def _write_lock(settings: Settings, entries: dict[str, LockEntry]) -> None:
    settings.lock_path.write_text(dump_lock(entries), encoding="utf-8")


def _current_sha(settings: Settings, name: str) -> str | None:
    return collect(settings, WorktreeSource(settings.root)).get(name)


def cmd_accept(settings: Settings, args: argparse.Namespace) -> int:
    approved = (args.approved_by or "").strip() or None
    if os.environ.get(ACCEPT_ENV, "").strip().lower() == "deny" and approved is None:
        print(f"{DENY_MESSAGE}。人同意後加 --approved-by \"<誰、原話>\" 再跑", file=sys.stderr)
        return 1
    entries = _load_lock(settings)
    sha = _current_sha(settings, args.name)
    if sha is None:
        if args.name not in entries:
            print(f"找不到提示詞 {args.name}，鎖檔也沒有", file=sys.stderr)
            return 2
        del entries[args.name]
        _write_lock(settings, entries)
        print(f"{args.name} 的檔案已刪，從鎖檔移除。把 {settings.lock} 提交再推")
        return 0
    entries[args.name] = LockEntry(sha=sha, status=STATUS_UNEVALUATED,
                                   updated_at=_stamp(_now()), approved_by=approved)
    _write_lock(settings, entries)
    print(f"{args.name} 記為{STATUS_UNEVALUATED}（{sha}）。把 {settings.lock} 提交再推")
    return 0


def _read_result(path: Path) -> dict[str, object]:
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"評估指令寫的結果檔不是 JSON，只記結束碼：{exc}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def cmd_eval(settings: Settings, args: argparse.Namespace) -> int:
    command = settings.eval_command(args.name)
    if command is None:
        print(f"{CONFIG_NAME} 的 [eval] 沒有登記 {args.name} 的評估指令", file=sys.stderr)
        return 2
    sha = _current_sha(settings, args.name)
    if sha is None:
        print(f"找不到提示詞 {args.name}", file=sys.stderr)
        return 2
    now = _now()
    run_tag = default_run_tag(args.name, sha, git_sha=_git_short_sha(settings.root), now=now)
    with tempfile.TemporaryDirectory() as tmp:
        result_path = Path(tmp) / "result.json"
        env = {**os.environ, "DEV_PROMPTS_NAME": args.name, "DEV_PROMPTS_SHA": sha,
               "DEV_PROMPTS_RUN_TAG": run_tag, "DEV_PROMPTS_RESULT": str(result_path)}
        print(f"跑評估：{' '.join(command)}（run tag {run_tag}）")
        try:
            code = subprocess.run(command, cwd=settings.root, env=env, check=False).returncode
        except OSError as exc:
            print(f"評估指令跑不起來，鎖檔沒動：{exc}", file=sys.stderr)
            return 2
        result = _read_result(result_path)
    reported_tag = result.get("run_tag")
    entry = LockEntry(
        sha=sha,
        status=STATUS_PASSED if code == 0 else STATUS_FAILED,
        updated_at=_stamp(now),
        run_tag=reported_tag if isinstance(reported_tag, str) and reported_tag else run_tag,
        passed=_int_or_none(result.get("passed")),
        total=_int_or_none(result.get("total")),
    )
    entries = _load_lock(settings)
    entries[args.name] = entry
    _write_lock(settings, entries)
    counts = f"，通過 {entry.passed}/{entry.total}" if entry.passed is not None else ""
    print(f"{args.name} 記為{entry.status}（{sha}{counts}）。把 {settings.lock} 提交再推")
    if code != 0:
        print(f"評估指令結束碼 {code}；鎖檔照記{STATUS_FAILED}，要不要提交由人決定", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    config_help = f"設定檔路徑，預設目前目錄的 {CONFIG_NAME}"
    parser = argparse.ArgumentParser(prog="dev-prompts", description="提示詞指紋與鎖檔")
    parser.add_argument("--config", help=config_help)
    # 子命令也收 --config：hook 的 args 接在 entry 之後（`check --pre-push --config x`）。
    # SUPPRESS：沒給時不蓋掉最上層的值
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help=config_help)
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", parents=[common], help="提示詞指紋跟鎖檔一致才回 0；只讀")
    check.add_argument("--ref", help="比對這個 commit 的內容，不看工作目錄")
    check.add_argument("--pre-push", action="store_true",
                       help="pre-push hook 用：只在推到主幹時檢查，比對要推上去的 commit")
    check.set_defaults(func=cmd_check)

    ev = sub.add_parser("eval", parents=[common], help="跑登記的評估指令，依結束碼寫鎖檔")
    ev.add_argument("name")
    ev.set_defaults(func=cmd_eval)

    acc = sub.add_parser("accept", parents=[common], help="不跑評估，直接把新指紋寫進鎖檔（未評估）")
    acc.add_argument("name")
    acc.add_argument("--approved-by", help="誰同意、原話；一起記進鎖檔")
    acc.set_defaults(func=cmd_accept)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = Path(args.config) if args.config else Path.cwd() / CONFIG_NAME
    try:
        settings = load_settings(config)
        return int(args.func(settings, args))
    except (SettingsError, LockFileError) as exc:
        print(f"dev-prompts：{exc}", file=sys.stderr)
        return 2

