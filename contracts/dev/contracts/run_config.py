"""LangGraph 執行配置：寫入端與讀取端放在一起。

`config` 裡放兩類跟引擎無關的東西：

1. **租戶與身分 context**（`tenant_id`／`user_id`／`user_token`）。身分只能由
   state／config 注入，不能是 LLM 可填的 tool 參數：LLM 填得了 tool 參數，填不了
   `configurable`。
2. **追蹤 callbacks**：由呼叫端注入，這裡原樣放進 `config["callbacks"]`，不認得
   任何特定追蹤系統。

對話引擎與批次執行都要組同一份 config，所以抽的是「組 config」這件事，不是執行器。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig

# 這次請求是自動化測試產生的（呼叫端帶了 `X-Data-Origin: test`）。由 HTTP 中介層在
# 請求開始時設、結束時還原；`bearer_headers()` 據此把標頭轉發給下游服務，讓下游把
# 這次寫入標成測試資料。只有「是測試」這一個方向，不能標成別的來源。
DATA_ORIGIN_TEST: ContextVar[bool] = ContextVar("data_origin_test", default=False)


@dataclass(frozen=True)
class RunContext:
    """一次執行的租戶與身分 context。

    `thread_id` 是唯一必填：checkpointer 用它當鍵，沒有就沒有持久化。
    其餘可選，例如批次執行沒有「使用者在線」的概念時 `user_id` 可以是 None。
    """

    thread_id: str
    tenant_id: str | None = None
    user_id: str | None = None
    user_token: str | None = None
    app_name: str | None = None
    # 接入端給的**原始**對話鍵。`thread_id` 可能被接入端雜湊過，流程裡取不回原值，
    # 而有些流程需要知道自己綁的是哪一筆外部紀錄。這一層不知道它是什麼，也不假設；
    # 它可不可信由接入端決定（例如驗過擁有權才轉交）。
    binding_ref: str | None = None


def build_run_config(
    ctx: RunContext,
    callbacks: Sequence[BaseCallbackHandler] = (),
) -> RunnableConfig:
    """組 LangGraph 的 `config`：`configurable`，加上呼叫端注入的 `callbacks`。

    `callbacks` 原樣依序放進 `config["callbacks"]`；空的時候**不放** `callbacks`
    鍵，也不放 `metadata`。追蹤要不要開、用哪一套，由組裝根決定。

    只放**非 None 的**欄位進 `configurable`：塞 None 會讓下游
    `config["configurable"].get("tenant_id")` 分不出「沒傳」與「傳了 None」，
    而 `read_run_context()` 的呼叫端正是靠這個區分擋掉缺租戶 context 的呼叫。
    """
    configurable: dict[str, Any] = {"thread_id": ctx.thread_id}
    if ctx.tenant_id:
        configurable["tenant_id"] = ctx.tenant_id
    if ctx.user_id:
        configurable["user_id"] = ctx.user_id
    if ctx.user_token:
        configurable["user_token"] = ctx.user_token
    if ctx.app_name:
        configurable["app_name"] = ctx.app_name
    if ctx.binding_ref:
        configurable["binding_ref"] = ctx.binding_ref

    config: RunnableConfig = {"configurable": configurable}

    if callbacks:
        config["callbacks"] = list(callbacks)
        # 這些 metadata 鍵是 Langfuse 的 LangChain callback 會讀的慣例名稱；其他
        # callback 不認得就忽略。只放字串，不引入任何追蹤套件。
        metadata: dict[str, Any] = {
            "langfuse_user_id": ctx.user_id or ctx.thread_id,
            "langfuse_session_id": ctx.thread_id,
        }
        tags = []
        if ctx.app_name:
            tags.append(f"app:{ctx.app_name}")
        if ctx.tenant_id:
            tags.append(f"tenant:{ctx.tenant_id}")
        if tags:
            metadata["langfuse_tags"] = tags
        config["metadata"] = metadata

    return config


# ── 讀取端：tool 從 config 取回身分 ────────────────────────────────────────
#
# 「身分只從 config 來、絕不從 tool 參數來」是一條安全不變量，`read_run_context()`
# 是它唯一的執行點。各 tool 各寫一份的話會分岔，而分岔的方向通常是「比較寬鬆的
# 那份說了算」。寫入端與讀取端並排，寫了什麼與讀得到什麼一眼可見。


def read_run_context(config: Mapping[str, object] | None) -> dict:
    """從 LangGraph config 取回租戶與身分 context。

    缺 config 直接 raise 而不是回空 dict：回空 dict 會讓缺租戶 context 的呼叫
    一路走到下游服務才失敗，或更糟，以 `tenant_id=None` 寫入一批無法歸屬的紀錄。
    """
    if not config:
        raise RuntimeError("Tool 呼叫缺少 RunnableConfig — 無法取得使用者 context")
    raw = config.get("configurable")
    cfg: Mapping[str, object] = raw if isinstance(raw, Mapping) else {}
    return {
        "tenant_id": cfg.get("tenant_id"),
        "user_id": cfg.get("user_id"),
        "user_token": cfg.get("user_token"),  # 呼叫下游 REST 用的 bearer token
    }


def bearer_headers(ctx: dict) -> dict:
    """把 `read_run_context()` 的結果轉成呼叫下游 REST 的 Authorization header。"""
    if not ctx.get("user_token"):
        raise RuntimeError("Tool 呼叫缺少 user_token — 下游 REST 需要 bearer token")
    headers = {"Authorization": f"Bearer {ctx['user_token']}"}
    if DATA_ORIGIN_TEST.get():
        headers["X-Data-Origin"] = "test"
    return headers
