"""`dev.eval.events.validate_event_names`——未登記的事件名稱要被擋下來。"""
from __future__ import annotations

import pytest

from dev.eval.events import KNOWN_EVENTS, validate_event_names


def test_known_event_names_pass():
    observations = [{"turn_index": 0, "events": [{"event": "field_asked"}]}]
    validate_event_names(observations)  # 不 raise 就是過


def test_unknown_event_name_raises():
    observations = [{"turn_index": 0, "events": [{"event": "slot_requested"}]}]
    with pytest.raises(ValueError, match="未登記的事件名稱"):
        validate_event_names(observations)


def test_plain_string_events_are_also_supported():
    """有些呼叫端可能直接放事件名字串而非 dict——兩種形狀都要能驗。"""
    observations = [{"turn_index": 0, "events": ["field_asked"]}]
    validate_event_names(observations)


def test_all_known_events_have_non_empty_description():
    """詞彙表本身的完整性：每個登記的事件都要有說明，不能只留一個名字。"""
    for name, desc in KNOWN_EVENTS.items():
        assert desc.strip(), f"{name} 沒有說明"
