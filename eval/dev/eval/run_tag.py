"""`build_run_tag()`、`git_short_sha()`：結果檔名與 experiment `run_name` 共用的
唯一 tag。`cases_version`、`extractor_tag` 由呼叫端提供。

`run_name` 若只到「日」，同一天重跑（本地測試、除錯迭代很常見）會落進同一個
experiment，後面的靜默覆蓋前面的，side-by-side 比較就不成立。所以時間戳到「秒」，
再加 short git sha，讓 run 名稱能直接對回是哪個 commit 的結果。
"""
from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path


def git_short_sha(*, cwd: Path | None = None) -> str:
    """目前 checkout 的 commit 短 sha。取不到（非 git repo、或找不到 git 執行檔）
    時退回 `"nogit"`，不讓呼叫端因為這個附加資訊而跑不動。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd, capture_output=True, text=True, timeout=5, check=True,
        )
        return result.stdout.strip() or "nogit"
    except (subprocess.SubprocessError, OSError):   # 不在 repo、沒裝 git、逾時
        return "nogit"


def build_run_tag(
    *,
    cases_version: str,
    extractor_tag: str,
    git_sha: str,
    now: datetime,
    prompt_sha: str | None = None,
) -> str:
    """時間戳到秒，加 short sha，理由見模組 docstring。

    `now` 由呼叫端傳入，不在這裡呼叫 `datetime.now()`：純函式才好測，也讓呼叫端
    決定要不要統一用 UTC。

    `prompt_sha`：選填，評估的提示詞指紋（`dev-prompts eval` 經環境變數
    `DEV_PROMPTS_SHA` 傳給評估指令）。給了就在結尾加 `_p<指紋>`，結果檔與
    experiment 名稱看得出是哪一版提示詞。git sha 不夠：提示詞改了還沒提交時，
    兩次評估的 git sha 相同。"""
    run_ts = now.strftime("%Y-%m-%dT%H%M%SZ")
    tag = f"{cases_version}_{run_ts}_{extractor_tag}_{git_sha}"
    return f"{tag}_p{prompt_sha}" if prompt_sha else tag
