"""命令列：`dev-trace <trace id>` 或 `dev-trace --latest`。唯讀，不呼叫 LLM。

| 結束碼 | 意思 |
|---|---|
| 0 | 印出摘要 |
| 1 | 找不到：時間窗內沒有提問、trace id 撈不到 span，或 trace 裡沒有 invoke_agent |
| 2 | 設定或連線錯誤 |

設定都從命令列參數或環境變數取，參數優先：

| 參數 | 環境變數 | 說明 |
|---|---|---|
| `--url` | `OPENOBSERVE_URL` | OpenObserve 位址（必填） |
| `--org` | `OPENOBSERVE_ORG` | org（必填） |
| `--stream` | `OPENOBSERVE_STREAM` | trace stream，預設 `default` |
| | `OPENOBSERVE_AUTH` | 完整的 Authorization 標頭值；沒有就用下面兩個組 Basic |
| | `OPENOBSERVE_USER`、`OPENOBSERVE_PASSWORD` | 帳密 |
| `--service` | `DEV_TRACE_SERVICE` | `--latest` 只找這個服務的提問 |
| `--labels` | `DEV_TRACE_NODE_LABELS` | graphdoc 的節點標籤檔 |
| `--langfuse-project` | `LANGFUSE_PROJECT_ID` | 有給才印 Langfuse 網址 |
| `--langfuse-host` | `LANGFUSE_BASE_URL`、`LANGFUSE_HOST` | 預設 Langfuse Cloud |

密碼不開命令列參數：會留在 shell 歷史與程序列表裡。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, tzinfo
from pathlib import Path

from dev.trace.client import OpenObserve, SearchApi, SearchError, basic_auth, fetch_trace, latest_trace_id
from dev.trace.labels import load_labels
from dev.trace.render import render_text
from dev.trace.summary import Links, NoAgentRoot, summarize

EXIT_OK, EXIT_NOT_FOUND, EXIT_CONFIG = 0, 1, 2
#: 「最新一筆」找到根之後，往前多撈多久：HTTP 入口、graph 前的 MCP 連線開始得比根早
_BEFORE_ROOT_US = 10 * 60 * 1_000_000


class ConfigError(ValueError):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dev-trace", description="從 OpenObserve 印一次提問的固定格式摘要（唯讀）")
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("trace_id", nargs="?", help="trace id（32 位十六進位）")
    target.add_argument("--latest", action="store_true", help="最近 --minutes 分鐘內最新的一次提問")
    p.add_argument("--minutes", type=int, default=30, help="--latest 的時間窗，預設 30 分鐘")
    p.add_argument("--lookback-days", type=int, default=7, help="給 trace id 時往前找幾天，預設 7")
    p.add_argument("--url")
    p.add_argument("--org")
    p.add_argument("--stream")
    p.add_argument("--service")
    p.add_argument("--labels", type=Path)
    p.add_argument("--langfuse-project")
    p.add_argument("--langfuse-host")
    p.add_argument("--json", action="store_true", help="輸出 JSON（欄位同文字版）")
    p.add_argument("--utc", action="store_true", help="時間用 UTC 顯示，預設本機時區")
    return p


def _pick(value: str | None, env: Mapping[str, str], *names: str) -> str | None:
    if value:
        return value
    for name in names:
        if env.get(name):
            return env[name]
    return None


def _authorization(env: Mapping[str, str]) -> str:
    if env.get("OPENOBSERVE_AUTH"):
        return env["OPENOBSERVE_AUTH"]
    user, password = env.get("OPENOBSERVE_USER"), env.get("OPENOBSERVE_PASSWORD")
    if user and password:
        return basic_auth(user, password)
    raise ConfigError("沒有 OpenObserve 認證：設 OPENOBSERVE_AUTH，或 OPENOBSERVE_USER 與 OPENOBSERVE_PASSWORD")


def run(argv: Sequence[str], *, env: Mapping[str, str], api: SearchApi | None = None,
        now_us: Callable[[], int] = lambda: time.time_ns() // 1000, tz: tzinfo | None = None,
        out: Callable[[str], object] = sys.stdout.write, err: Callable[[str], object] = sys.stderr.write) -> int:
    """`api` 給替身時不讀 URL 與認證，其他設定照常。"""
    args = _parser().parse_args(argv)
    try:
        url = _pick(args.url, env, "OPENOBSERVE_URL")
        org = _pick(args.org, env, "OPENOBSERVE_ORG")
        stream = _pick(args.stream, env, "OPENOBSERVE_STREAM") or "default"
        if api is None:
            if not url or not org:
                raise ConfigError("要給 OpenObserve 位址與 org：--url、--org，或 OPENOBSERVE_URL、OPENOBSERVE_ORG")
            api = OpenObserve(url, org, _authorization(env))
        labels_path = args.labels or (Path(env["DEV_TRACE_NODE_LABELS"]) if env.get("DEV_TRACE_NODE_LABELS") else None)
        labels = load_labels(labels_path) if labels_path else None
        links = Links(openobserve_url=url, org=org, stream=stream,
                      langfuse_host=_pick(args.langfuse_host, env, "LANGFUSE_BASE_URL", "LANGFUSE_HOST"),
                      langfuse_project_id=_pick(args.langfuse_project, env, "LANGFUSE_PROJECT_ID"))
        end_us = now_us()
        if args.latest:
            service = _pick(args.service, env, "DEV_TRACE_SERVICE")
            window = f"最近 {args.minutes} 分鐘內" + (f"服務 {service} " if service else "")
            trace_id = latest_trace_id(api, stream=stream, service=service,
                                       start_us=end_us - args.minutes * 60_000_000, end_us=end_us)
            if trace_id is None:
                err(f"找不到：{window}沒有 invoke_agent 的提問\n")
                return EXIT_NOT_FOUND
            start_us = end_us - args.minutes * 60_000_000 - _BEFORE_ROOT_US
        else:
            trace_id = args.trace_id
            start_us = end_us - args.lookback_days * 86_400_000_000
        spans = fetch_trace(api, stream=stream, trace_id=trace_id, start_us=start_us, end_us=end_us)
        if not spans:
            err(f"找不到：trace {trace_id} 在查詢的時間窗內沒有 span\n")
            return EXIT_NOT_FOUND
        summary = summarize(spans, labels=labels, links=links)
    except NoAgentRoot as exc:
        err(f"找不到：{exc}\n")
        return EXIT_NOT_FOUND
    except (ConfigError, SearchError, ValueError, OSError) as exc:
        err(f"dev-trace：{exc}\n")
        return EXIT_CONFIG
    if args.json:
        out(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    else:
        zone = UTC if args.utc else (tz or datetime.now().astimezone().tzinfo or UTC)
        out(render_text(summary, tz=zone))
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> None:
    sys.exit(run(sys.argv[1:] if argv is None else argv, env=os.environ))
