"""`RecordStore`：對話紀錄的寫入與查詢介面。

實作要守的規則（Postgres 實作見 `dev.record.postgres`）：

1. 只增不改：回答、訊號、評估案例、存取紀錄寫了就不改不刪。評估案例改狀態是另寫
   一筆，以 `supersedes` 指向被取代的那筆，舊狀態查得到
2. 每筆異動都有具名行為者、毫秒時間戳與行為當下的角色
3. 不判斷誰看得到什麼：查詢只提供依使用者、依 agent、依租戶篩選，權限由項目在呼叫前決定；
   查看他人對話時，項目呼叫 `record_access` 留紀錄，看某一筆回答時呼叫 `record_answer_access`

用 `typing.Protocol`：實作不必繼承，形狀對得上就能注入。
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any, Protocol

from dev.record.model import (
    AccessRecord,
    Actor,
    Answer,
    AnswerPage,
    CaseRevision,
    CaseStatus,
    ConversationSummary,
    NewAnswer,
    ReviewItem,
    Signal,
    SignalKind,
)


class CaseConflict(Exception):
    """評估案例同時被兩個人改：另一筆異動先寫進去了，這筆依據的版本已經不是最新。"""


class RecordStore(Protocol):
    # ── 寫入 ──────────────────────────────────────────────────────
    async def add_answer(self, new: NewAnswer) -> Answer:
        """寫一輪回答，回傳含 `answer_id` 與時間的那筆。"""
        ...

    async def add_signal(
        self,
        answer_id: str,
        kind: SignalKind,
        actor: Actor,
        *,
        subtype: str | None = None,
        note: str | None = None,
    ) -> Signal:
        """對一筆回答寫一個訊號。來源由種類決定。回答不存在丟 `LookupError`。"""
        ...

    async def create_case(
        self,
        answer_id: str,
        expected_output: dict[str, Any],
        actor: Actor,
        *,
        reference_answer: str | None = None,
        status: CaseStatus = CaseStatus.PENDING,
    ) -> CaseRevision:
        """把一筆回答轉成評估案例。一筆回答只能有一個案例，重複轉丟 `CaseConflict`。

        `expected_output` 是 `dev.eval` 的案例格式（`per_turn`、`final_assert`、`never`）。
        `reference_answer` 是確認人寫的正解原文，給人讀，比對不用它。
        """
        ...

    async def set_case_status(self, case_id: str, status: CaseStatus, actor: Actor) -> CaseRevision:
        """改案例狀態：另寫一筆取代目前那筆。兩人同時改時後到的丟 `CaseConflict`。"""
        ...

    async def record_access(self, viewer: Actor, conversation_key: str, *, reason: str | None = None) -> AccessRecord:
        """記一次「查看他人對話」。"""
        ...

    # ── 查詢 ──────────────────────────────────────────────────────
    async def get_answer(self, answer_id: str) -> Answer | None: ...

    async def signals_of(self, answer_id: str) -> list[Signal]: ...

    async def conversations(
        self,
        user_id: str,
        *,
        agent: str | None = None,
        tenant_id: str | None = None,
        limit: int = 50,
    ) -> list[ConversationSummary]:
        """某使用者的對話列表，最近的在前。給「過去的對話」。"""
        ...

    async def answers_of(self, conversation_key: str) -> list[Answer]:
        """某段對話的回答，照時間排。給接回對話。"""
        ...

    async def review_queue(self, *, agent: str | None = None, limit: int = 100) -> list[ReviewItem]:
        """待確認佇列：有倒讚或系統訊號、還沒轉成評估案例的回答，最新的在前。"""
        ...

    async def case_history(self, case_id: str) -> list[CaseRevision]:
        """一個案例的所有版本，舊的在前。"""
        ...

    async def current_cases(
        self, *, agent: str | None = None, status: CaseStatus | None = None
    ) -> list[CaseRevision]:
        """每個案例目前那一版。"""
        ...

    async def accepted_cases(self, *, agent: str | None = None) -> list[dict[str, Any]]:
        """目前狀態是「已收」的案例，連同來源回答，回傳純 dict。

        形狀是 `dev.eval.recorded.RecordedCaseSource` 要的那一種，`dev.eval` 不必
        import 本套件就能讀。
        """
        ...

    async def accesses_of(self, conversation_key: str) -> list[AccessRecord]:
        """某段對話被他人查看的紀錄（含依單筆回答記的）。"""
        ...


class RecordAdminStore(RecordStore, Protocol):
    """管理端讀紀錄要的另外幾個方法，給 `dev.chat.record_admin`。

    分開一個 Protocol：只實作 `RecordStore` 的既有 store（例如項目自己的記憶體版）照舊能交給
    `record_turns`、`build_record_router`，不必跟著補這幾個方法。
    """

    async def record_answer_access(
        self, viewer: Actor, answer_id: str, *, reason: str | None = None
    ) -> AccessRecord:
        """記一次「查看某一筆回答」，對話鍵取自那筆回答。回答不存在丟 `LookupError`。"""
        ...

    async def accesses_of_answer(self, answer_id: str) -> list[AccessRecord]:
        """某一筆回答被查看的紀錄，舊的在前。"""
        ...

    async def answers_of_agent(
        self,
        agent: str,
        *,
        tenant_ids: Collection[str] | None = None,
        entries: Collection[str] | None = None,
        exclude_entries: Collection[str] | None = None,
        outcomes: Collection[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> AnswerPage:
        """依 agent 列出回答，新的在前，給管理端。

        - `tenant_ids`：只列這些租戶；`None` 不限。空集合列不出任何一筆
        - `entries`：只列這些入口；`exclude_entries`：排除這些入口（沒有入口的那些照列）
        - `outcomes`：只列這些結局
        - `since` 含、`until` 不含，比對寫入時間
        - `cursor`：上一頁的 `next_cursor`；認不得丟 `ValueError`
        """
        ...
