"""資料型別的規則，不要資料庫。"""

from __future__ import annotations

import pytest

from dev.record import Actor, AgentVersion, ConversationKey, NewAnswer, SignalKind, TurnKind
from dev.record.model import check_signal

KEY = "demo:tenant-a:user-a:0123456789abcdef"


def _new(**overrides: object) -> NewAnswer:
    fields: dict[str, object] = {
        "conversation_key": KEY,
        "client_thread_id": "thread-1",
        "tenant_id": "tenant-a",
        "actor": Actor("user-a", "member"),
        "version": AgentVersion(graph="g1", prompt="p1"),
        "trace_id": "trace-1",
        "turn_kind": TurnKind.MESSAGE,
        "question": "q",
        "answer": "a",
        "tool_calls": (),
        "outcome": "done",
    }
    fields.update(overrides)
    return NewAnswer(**fields)  # type: ignore[arg-type]


def test_actor_needs_user_and_role() -> None:
    with pytest.raises(ValueError):
        Actor("user-a", "")
    with pytest.raises(ValueError):
        Actor("", "member")


def test_conversation_key_round_trip() -> None:
    key = ConversationKey.parse(KEY)
    assert (key.agent, key.tenant_id, key.user_id) == ("demo", "tenant-a", "user-a")
    assert str(key) == KEY


@pytest.mark.parametrize("bad", ["demo:tenant-a:user-a", "demo::user-a:abc", "a:b:c:d:e"])
def test_conversation_key_rejects_wrong_shape(bad: str) -> None:
    with pytest.raises(ValueError):
        ConversationKey.parse(bad)


def test_answer_must_belong_to_the_asker() -> None:
    with pytest.raises(ValueError, match="提問者"):
        _new(actor=Actor("user-b", "member"))


def test_answer_tenant_must_match_key() -> None:
    with pytest.raises(ValueError, match="提問者"):
        _new(tenant_id="tenant-b")


def test_colons_in_tenant_or_user_are_supported() -> None:
    """身分提供者給的 id 可能含冒號：給了租戶與使用者就照中段核對，不從字串猜。"""
    key = "demo:org:1:provider:42:0123456789abcdef"
    new = _new(conversation_key=key, tenant_id="org:1", actor=Actor("provider:42", "member"))
    assert (new.key.agent, new.key.tenant_id, new.key.user_id, new.key.thread_hash) == (
        "demo", "org:1", "provider:42", "0123456789abcdef"
    )
    with pytest.raises(ValueError):
        ConversationKey.parse(key)  # 沒給就拆不出唯一答案
    with pytest.raises(ValueError):
        _new(conversation_key=key, tenant_id="org:1", actor=Actor("provider:43", "member"))


def test_signal_rules() -> None:
    check_signal(SignalKind.THUMBS_DOWN, None, "說明")
    check_signal(SignalKind.SYSTEM, "empty_result", None)
    with pytest.raises(ValueError):
        check_signal(SignalKind.SYSTEM, None, None)
    with pytest.raises(ValueError):
        check_signal(SignalKind.SYSTEM, "Bad-Name", None)
    with pytest.raises(ValueError):
        check_signal(SignalKind.THUMBS_DOWN, "empty_result", None)
    with pytest.raises(ValueError):
        check_signal(SignalKind.THUMBS_DOWN, None, "x" * 501)
