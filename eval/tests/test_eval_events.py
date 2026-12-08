"""`dev.eval.events.validate_event_names`——未登記的事件名稱要被擋下來。"""
from __future__ import annotations

import pytest

from dev.eval.events import KNOWN_EVENTS, check_extra_events, validate_event_names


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


# ---- extra_events：項目自己的事件表 ----

_ONLY_EXTRA = [{"turn_index": 0, "events": [{"event": "step_skipped"}]}]
_EXTRA = {"step_skipped": "假事件：測試用的項目專屬事件"}


def test_extra_event_passes_with_table():
    validate_event_names(_ONLY_EXTRA, _EXTRA)


def test_extra_event_raises_without_table():
    with pytest.raises(ValueError, match="未登記的事件名稱"):
        validate_event_names(_ONLY_EXTRA)


def test_unknown_message_names_both_registries():
    with pytest.raises(ValueError) as exc:
        validate_event_names(_ONLY_EXTRA)
    assert "KNOWN_EVENTS" in str(exc.value)
    assert "extra_events" in str(exc.value)


def test_known_events_unchanged_after_extra_merge():
    before = dict(KNOWN_EVENTS)
    extra = dict(_EXTRA)
    validate_event_names(_ONLY_EXTRA, extra)
    assert KNOWN_EVENTS == before
    assert extra == _EXTRA
    with pytest.raises(ValueError):          # 上一次呼叫的表不會殘留
        validate_event_names(_ONLY_EXTRA)


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"field_asked": "改寫共用說明"}, "已是共用事件"),
        ({"step_skipped": ""}, "沒有說明"),
        ({"step_skipped": "   \n"}, "沒有說明"),
        ({"": "假說明"}, "非空字串"),
        ({1: "假說明"}, "非空字串"),
    ],
)
def test_bad_extra_events_raise(extra, match):
    with pytest.raises(ValueError, match=match):
        check_extra_events(extra)
