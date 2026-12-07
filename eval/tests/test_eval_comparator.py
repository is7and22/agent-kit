"""`dev.eval.comparator` 的金絲雀：比對裝置本身要被驗證，否則「跑完了、全綠」
可能只是斷言沒作用。

不跑任何 LangGraph：`compare_case` 只吃 `expected_output` 與觀察值兩個資料結構，
可以完全用手造資料驗證比對邏輯有沒有牙齒。斷言語法見模組 docstring。
"""
from __future__ import annotations

from dev.eval.comparator import compare_case


def _obs(turn_index, state=None, events=()):
    return {"turn_index": turn_index, "state": state or {}, "events": list(events)}


# ── 核心金絲雀：比對邏輯真的會紅 ────────────────────────────────────

def test_state_mismatch_is_caught():
    expected = {"per_turn": [{"turn": 0, "assert": ["topic.presence=explicit"]}]}
    observations = [_obs(0, state={"topic": {"presence": "not_mentioned", "value": None}})]
    result = compare_case("CANARY-1", expected, observations)
    assert not result.passed
    assert result.first_divergence_turn == 0
    assert any(d.kind == "per_turn.assert" for d in result.divergences)


def test_missing_expected_event_is_caught():
    expected = {"per_turn": [{"turn": 0, "events": ["flow_completed"]}]}
    observations = [_obs(0, events=[{"event": "field_asked", "field": "topic"}])]
    result = compare_case("CANARY-2", expected, observations)
    assert not result.passed
    assert any(d.kind == "per_turn.events" for d in result.divergences)


def test_forbidden_event_present_is_caught():
    expected = {"per_turn": [{"turn": 0, "events_absent": ["high_risk_intercepted"]}]}
    observations = [_obs(0, events=[{"event": "high_risk_intercepted"}])]
    result = compare_case("CANARY-3", expected, observations)
    assert not result.passed
    assert any(d.kind == "per_turn.events_absent" for d in result.divergences)


def test_never_rule_with_count_threshold_is_caught():
    expected = {"never": ["same_field_asked_consecutively(field=status,count=>=3)"]}
    observations = [
        _obs(0, events=[{"event": "field_asked", "field": "status"}]),
        _obs(1, events=[{"event": "same_field_asked_consecutively", "field": "status", "count": 2}]),
        _obs(2, events=[{"event": "same_field_asked_consecutively", "field": "status", "count": 3}]),
    ]
    result = compare_case("CANARY-4", expected, observations)
    assert not result.passed
    assert any(d.kind == "never" for d in result.divergences)


def test_never_rule_below_threshold_passes():
    """反向：count 沒到門檻不該誤判——只寫紅色金絲雀會讓比對邏輯偏向「永遠不通過」
    也測不出來，這裡確認合法情況真的能過。"""
    expected = {"never": ["same_field_asked_consecutively(field=status,count=>=3)"]}
    observations = [
        _obs(0, events=[{"event": "same_field_asked_consecutively", "field": "status", "count": 2}]),
    ]
    result = compare_case("CANARY-5", expected, observations)
    assert result.passed


def test_never_rule_plain_event_name_without_params():
    """`never` 允許不帶括號的純事件名（無 field/after_turn/count 過濾）。"""
    expected = {"never": ["form_slots_cleared"]}
    observations = [_obs(0, events=[{"event": "form_slots_cleared"}])]
    result = compare_case("CANARY-5B", expected, observations)
    assert not result.passed
    assert any(d.kind == "never" for d in result.divergences)


def test_extra_actual_keys_do_not_fail_subset_match():
    """只斷言路徑指到的欄位：`actual` 多出來的欄位（例如這裡的 value）不算不符。"""
    expected = {"per_turn": [{"turn": 0, "assert": ["topic.presence=explicit"]}]}
    observations = [_obs(0, state={"topic": {"presence": "explicit", "value": "每週例會"}})]
    result = compare_case("CANARY-6", expected, observations)
    assert result.passed


def test_first_divergence_turn_picks_earliest():
    """串連效應：多輪都不符時，first_divergence_turn 要指向最早那一輪，不是隨便一個。"""
    expected = {
        "per_turn": [
            {"turn": 0, "assert": ["a.presence=explicit"]},
            {"turn": 1, "assert": ["b.presence=explicit"]},
        ]
    }
    observations = [
        _obs(0, state={"a": {"presence": "not_mentioned"}}),
        _obs(1, state={"b": {"presence": "not_mentioned"}}),
    ]
    result = compare_case("CANARY-7", expected, observations)
    assert result.first_divergence_turn == 0


def test_fully_matching_case_passes():
    expected = {
        "per_turn": [{"turn": 0, "assert": ["topic.presence=explicit"], "events": ["field_asked"]}],
        "never": ["form_slots_cleared"],
    }
    observations = [_obs(
        0,
        state={"topic": {"presence": "explicit", "value": "每週例會"}},
        events=[{"event": "field_asked", "field": "status"}],
    )]
    result = compare_case("CANARY-8", expected, observations)
    assert result.passed
    assert result.first_divergence_turn is None


def test_final_assert_checked_against_last_turn():
    expected = {
        "per_turn": [
            {"turn": 0, "assert": ["a.presence=explicit"]},
            {"turn": 1, "assert": ["a.presence=explicit"]},
        ],
        "final_assert": ["a.value=定案值"],
    }
    observations = [
        _obs(0, state={"a": {"presence": "explicit", "value": "暫定"}}),
        _obs(1, state={"a": {"presence": "explicit", "value": "還沒到"}}),
    ]
    result = compare_case("CANARY-8B", expected, observations)
    assert not result.passed
    assert any(d.kind == "final_assert" and d.turn_index == 1 for d in result.divergences)


# ── .contains= 後綴 ─────────────────────────────────────────────

def test_contains_suffix_matches_substring_in_nested_value_key():
    """`current` 是 `{"value": "..."}` 時，`.contains=` 要穿透到 `value` 去比對，
    不是直接跟整個 dict 比。"""
    expected = {"per_turn": [{"turn": 0, "assert": ["schedule.current.contains=小時"]}]}
    observations = [_obs(0, state={"schedule": {"current": {"value": "每日約三至四小時"}}})]
    result = compare_case("CANARY-9", expected, observations)
    assert result.passed


def test_contains_suffix_rejects_missing_substring():
    expected = {"per_turn": [{"turn": 0, "assert": ["schedule.current.contains=小時"]}]}
    observations = [_obs(0, state={"schedule": {"current": {"value": "尚可"}}})]
    result = compare_case("CANARY-10", expected, observations)
    assert not result.passed


# ── .exists= 後綴：值不具決定性，但存在性本身是要測的事 ──────────

def test_exists_true_passes_when_key_present_with_real_value():
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_thread.exists=true"]}]}
    observations = [_obs(0, state={"a": {"from_thread": "eval-thread-C-006"}})]
    assert compare_case("CANARY-EXISTS-1", expected, observations).passed


def test_exists_true_fails_when_key_missing():
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_thread.exists=true"]}]}
    observations = [_obs(0, state={"a": {}})]
    result = compare_case("CANARY-EXISTS-2", expected, observations)
    assert not result.passed


def test_exists_true_fails_when_value_is_none():
    """鍵存在但值是 None——算「不存在」，不是「存在但值剛好是 None」。"""
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_thread.exists=true"]}]}
    observations = [_obs(0, state={"a": {"from_thread": None}})]
    result = compare_case("CANARY-EXISTS-3", expected, observations)
    assert not result.passed


def test_exists_true_fails_when_value_is_empty_string():
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_thread.exists=true"]}]}
    observations = [_obs(0, state={"a": {"from_thread": ""}})]
    result = compare_case("CANARY-EXISTS-4", expected, observations)
    assert not result.passed


def test_exists_false_passes_when_key_missing():
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_turn.exists=false"]}]}
    observations = [_obs(0, state={"a": {"from_thread": "x"}})]
    assert compare_case("CANARY-EXISTS-5", expected, observations).passed


def test_exists_false_fails_when_key_present_with_real_value():
    expected = {"per_turn": [{"turn": 0, "assert": ["a.from_turn.exists=false"]}]}
    observations = [_obs(0, state={"a": {"from_turn": 3}})]
    result = compare_case("CANARY-EXISTS-6", expected, observations)
    assert not result.passed


def test_exists_zero_and_false_values_count_as_existing():
    """`0`/`False` 是實質的值，不是「不存在」——跟空字串/None 不同，見
    `_exists()` docstring。"""
    expected = {"per_turn": [{"turn": 0, "assert": ["a.n.exists=true", "a.flag.exists=true"]}]}
    observations = [_obs(0, state={"a": {"n": 0, "flag": False}})]
    assert compare_case("CANARY-EXISTS-7", expected, observations).passed


# ── 值域列表、物件列表索引 ─────────────────────────────────────

def test_value_domain_list_assertion_passes_and_is_sequence_sensitive():
    expected = {"per_turn": [{"turn": 0, "assert": ["status.attributions=[user_stated,third_party_stated]"]}]}
    observations = [_obs(0, state={"status": {"attributions": ["user_stated", "third_party_stated"]}})]
    result = compare_case("CANARY-12", expected, observations)
    assert result.passed


def test_value_domain_list_assertion_mismatch_is_caught():
    expected = {"per_turn": [{"turn": 0, "assert": ["status.attributions=[user_stated,third_party_stated]"]}]}
    observations = [_obs(0, state={"status": {"attributions": ["third_party_stated", "user_stated"]}})]
    result = compare_case("CANARY-13", expected, observations)
    assert not result.passed


def test_indexed_object_list_path_assertion():
    expected = {"per_turn": [{"turn": 0, "assert": ["schedule.superseded[0].from_turn=2"]}]}
    observations = [_obs(0, state={"schedule": {"superseded": [{"from_turn": 2, "value": "尚可"}]}})]
    result = compare_case("CANARY-14", expected, observations)
    assert result.passed


def test_indexed_object_list_path_out_of_range_is_caught():
    expected = {"per_turn": [{"turn": 0, "assert": ["schedule.superseded[1].from_turn=2"]}]}
    observations = [_obs(0, state={"schedule": {"superseded": [{"from_turn": 2, "value": "尚可"}]}})]
    result = compare_case("CANARY-15", expected, observations)
    assert not result.passed


def test_bool_and_int_literal_values_are_type_coerced_not_compared_as_strings():
    expected = {"per_turn": [{"turn": 0, "assert": ["status.records_count=1", "status.both_retained=false"]}]}
    observations = [_obs(0, state={"status": {"records_count": 1, "both_retained": False}})]
    result = compare_case("CANARY-16", expected, observations)
    assert result.passed
