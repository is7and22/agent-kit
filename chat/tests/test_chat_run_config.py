"""`dev.contracts.run_config`：組 config 的寫入端與讀取端。

`build_run_config` 組的 config 直接決定 tool 拿不拿得到租戶 context。組錯一個欄位
不會報錯，只會讓讀取端在執行期 raise，症狀離原因很遠，所以形狀要鎖住。
"""
from __future__ import annotations

import pytest
from langchain_core.callbacks import BaseCallbackHandler

from dev.contracts.run_config import (
    DATA_ORIGIN_TEST,
    RunContext,
    bearer_headers,
    build_run_config,
    read_run_context,
)


class _Handler(BaseCallbackHandler):
    """佔位用的 callback handler，不做任何事。"""


def test_minimal_config_has_only_thread_id():
    assert build_run_config(RunContext("t1")) == {"configurable": {"thread_id": "t1"}}


def test_none_fields_are_omitted_not_set_to_none():
    """沒傳的欄位**不能**以 None 出現在 configurable 裡，否則「沒傳」與「傳了 None」
    分不出來。"""
    configurable = build_run_config(RunContext("t1"))["configurable"]
    assert set(configurable) == {"thread_id"}, f"多出了不該有的鍵：{configurable}"


def test_full_config_shape():
    cb = _Handler()
    got = build_run_config(
        RunContext("t1", tenant_id="tn1", user_id="u1", user_token="fake-token", app_name="demo"),
        callbacks=[cb],
    )
    assert got == {
        "configurable": {
            "thread_id": "t1", "tenant_id": "tn1",
            "user_id": "u1", "user_token": "fake-token", "app_name": "demo",
        },
        "callbacks": [cb],
        "metadata": {
            "langfuse_user_id": "u1",
            "langfuse_session_id": "t1",
            "langfuse_tags": ["app:demo", "tenant:tn1"],
        },
    }


def test_callbacks_are_passed_through_in_sequence():
    a, b = _Handler(), _Handler()
    got = build_run_config(RunContext("t1"), callbacks=(a, b))
    assert got["callbacks"] == [a, b]
    assert got["callbacks"][0] is a and got["callbacks"][1] is b


def test_no_callback_means_no_tracing_keys():
    """沒注入 callback 就不該出現 callbacks／metadata：不追蹤是合法狀態，不是缺漏。"""
    got = build_run_config(RunContext("t1", user_id="u1"), callbacks=())
    assert "callbacks" not in got
    assert "metadata" not in got


def test_user_id_falls_back_to_thread_id_for_tracing():
    """批次執行常沒有 user_id，此時用 thread_id 兜底，trace 才有主體。"""
    got = build_run_config(RunContext("t1"), callbacks=[_Handler()])
    assert got["metadata"]["langfuse_user_id"] == "t1"


def test_binding_ref_is_forwarded():
    got = build_run_config(RunContext("t1", binding_ref="ref-1"))
    assert got["configurable"]["binding_ref"] == "ref-1"


# ── 讀取端 ───────────────────────────────────────────────────────────

def test_read_run_context_round_trip():
    config = build_run_config(RunContext("t1", tenant_id="tn1", user_id="u1", user_token="fake-token"))
    assert read_run_context(config) == {
        "tenant_id": "tn1", "user_id": "u1", "user_token": "fake-token",
    }


def test_read_run_context_without_config_raises():
    """缺 config 要 raise，不回空 dict：回空 dict 會讓缺租戶 context 的呼叫一路走到下游。"""
    with pytest.raises(RuntimeError):
        read_run_context(None)


def test_bearer_headers_requires_token():
    with pytest.raises(RuntimeError):
        bearer_headers({"tenant_id": "tn1", "user_token": None})


@pytest.mark.parametrize(("is_test", "expected"), [
    (False, {"Authorization": "Bearer fake-token"}),
    (True, {"Authorization": "Bearer fake-token", "X-Data-Origin": "test"}),
])
def test_bearer_headers_forwards_data_origin(is_test: bool, expected: dict) -> None:
    token = DATA_ORIGIN_TEST.set(is_test)
    try:
        assert bearer_headers({"user_token": "fake-token"}) == expected
    finally:
        DATA_ORIGIN_TEST.reset(token)
