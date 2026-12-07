"""確認閘門的政策判斷：純函式，不碰圖也不碰 LLM。"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from dev.chat.confirm_gate import (
    CONFIRM_CARD_TYPE, confirm_card_payload,
    needs_confirm, pending_confirmations, read_decision,
)

CLIENT = {"read_field", "scroll_to_field", "regenerate_field", "refine_field"}


def ai(*calls):
    return AIMessage(content="", tool_calls=[
        {"name": n, "args": a, "id": i, "type": "tool_call"} for n, a, i in calls
    ])


class TestNeedsConfirm:
    def test_default_is_confirm_when_no_policy(self):
        # 政策沒設定 ≠ 全部放行
        assert needs_confirm("regenerate_field", None) is True
        assert needs_confirm("read_field", None) is True

    def test_whitelisted_tool_runs_without_confirm(self):
        assert needs_confirm("read_field", {"read_field"}) is False

    def test_a_tool_nobody_declared_still_needs_confirm(self):
        """前端新增工具而忘了更新政策 → 要確認，不是靜默放行。"""
        assert needs_confirm("delete_everything", {"read_field"}) is True


class TestPendingConfirmations:
    def test_picks_up_the_write_call(self):
        msgs = [HumanMessage(content="重新生成目標"),
                ai(("regenerate_field", {"fieldKey": "goals"}, "c1"))]
        out = pending_confirmations(msgs, CLIENT, {"read_field"})
        assert [c["name"] for c in out] == ["regenerate_field"]

    def test_whitelisted_call_is_not_pending(self):
        msgs = [HumanMessage(content="他的目標寫了什麼"),
                ai(("read_field", {"fieldKey": "goals"}, "c1"))]
        assert pending_confirmations(msgs, CLIENT, {"read_field"}) == []

    def test_mixed_call_only_the_write_one_is_pending(self):
        msgs = [ai(("read_field", {"fieldKey": "goals"}, "c1"),
                   ("regenerate_field", {"fieldKey": "goals"}, "c2"))]
        out = pending_confirmations(msgs, CLIENT, {"read_field"})
        assert [c["id"] for c in out] == ["c2"]

    def test_server_side_tool_is_not_a_client_call(self):
        msgs = [ai(("search_library", {"q": "x"}, "c1"))]
        assert pending_confirmations(msgs, CLIENT, set()) == []

    def test_already_confirmed_call_is_not_pending_again(self):
        msgs = [ai(("regenerate_field", {"fieldKey": "goals"}, "c1"))]
        assert pending_confirmations(msgs, CLIENT, set(), already_confirmed=["c1"]) == []

    def test_only_the_latest_ai_message_counts(self):
        """歷史上早就執行過的呼叫不得被再攔一次。"""
        msgs = [
            ai(("regenerate_field", {"fieldKey": "goals"}, "old")),
            ToolMessage(content="ok", tool_call_id="old"),
            AIMessage(content="改好了。"),
        ]
        assert pending_confirmations(msgs, CLIENT, set()) == []

    def test_no_ai_message_at_all(self):
        assert pending_confirmations([HumanMessage(content="你好")], CLIENT, set()) == []


class TestCard:
    def test_card_says_which_field_by_title_not_key(self):
        calls = [{"id": "c1", "name": "regenerate_field",
                  "args": {"fieldKey": "summary_section"}}]
        card = confirm_card_payload(calls, field_titles={"summary_section": "摘要"})
        assert card["type"] == CONFIRM_CARD_TYPE
        act = card["payload"]["actions"][0]
        assert act["fieldTitle"] == "摘要"
        assert act["fieldKey"] == "summary_section"

    def test_missing_title_falls_back_to_the_key_not_blank(self):
        calls = [{"id": "c1", "name": "regenerate_field", "args": {"fieldKey": "goals"}}]
        card = confirm_card_payload(calls, field_titles={})
        assert card["payload"]["actions"][0]["fieldTitle"] == "goals"

    def test_refine_carries_the_instruction_regenerate_does_not(self):
        card = confirm_card_payload([
            {"id": "c1", "name": "refine_field",
             "args": {"fieldKey": "goals", "instruction": "語氣柔和一些"}},
            {"id": "c2", "name": "regenerate_field", "args": {"fieldKey": "goals"}},
        ])
        a, b = card["payload"]["actions"]
        assert a["instruction"] == "語氣柔和一些"
        assert b["instruction"] is None


class TestReadDecision:
    @pytest.mark.parametrize("value", [
        None, {}, {"confirmed": False}, "yes", 1, [], {"Confirmed": True}, {"confirm": True},
    ])
    def test_anything_unrecognised_is_not_a_confirmation(self, value):
        assert read_decision(value) is False

    def test_explicit_confirmation(self):
        assert read_decision({"confirmed": True}) is True
