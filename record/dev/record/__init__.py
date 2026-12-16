"""`dev.record`：對話紀錄與訊號。

每一輪的回答、使用者回饋（倒讚、重新產生）、程式碼宣告的系統訊號、由人確認的評估
案例，只增不改。Postgres 實作在 `dev.record.postgres`（選用安裝 `dev-record[postgres]`），
這裡不 import 它：沒裝 psycopg 時型別與介面照樣可用。
"""

from __future__ import annotations

from dev.record.model import (
    REVIEW_KINDS,
    AccessRecord,
    Actor,
    AgentVersion,
    Answer,
    AnswerPage,
    CaseRevision,
    CaseStatus,
    ConversationKey,
    ConversationSummary,
    Decision,
    DecisionAction,
    NewAnswer,
    NodeTiming,
    ToolCallTarget,
    ReviewItem,
    Signal,
    SignalKind,
    SignalSource,
    TurnKind,
    TurnTiming,
)
from dev.record.store import CaseConflict, RecordAdminStore, RecordStore

__all__ = [
    "REVIEW_KINDS",
    "AccessRecord",
    "Actor",
    "AgentVersion",
    "Answer",
    "AnswerPage",
    "CaseConflict",
    "CaseRevision",
    "CaseStatus",
    "ConversationKey",
    "ConversationSummary",
    "Decision",
    "DecisionAction",
    "NewAnswer",
    "NodeTiming",
    "ToolCallTarget",
    "RecordAdminStore",
    "RecordStore",
    "ReviewItem",
    "Signal",
    "SignalKind",
    "SignalSource",
    "TurnKind",
    "TurnTiming",
]
