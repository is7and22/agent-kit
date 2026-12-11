"""trace 摘要：問 agent 一句之後，從 OpenObserve 撈同一個 trace id 的全部 span，印固定格式的摘要。

唯讀、不呼叫 LLM；同一筆查兩次輸出一樣。命令列見 `dev.trace.cli`。
"""
from dev.trace.client import OpenObserve, SearchApi, SearchError, fetch_trace, latest_trace_id
from dev.trace.labels import NodeLabels, load_labels, parse_labels
from dev.trace.render import render_text
from dev.trace.spans import Span, parse_span
from dev.trace.summary import Links, NoAgentRoot, summarize

__all__ = [
    "Links",
    "NoAgentRoot",
    "NodeLabels",
    "OpenObserve",
    "SearchApi",
    "SearchError",
    "Span",
    "fetch_trace",
    "latest_trace_id",
    "load_labels",
    "parse_labels",
    "parse_span",
    "render_text",
    "summarize",
]
