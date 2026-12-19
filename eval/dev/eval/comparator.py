"""比對邏輯：`expected_output` vs 執行時全深度記錄的觀察值。

只斷言狀態、事件、順序，不斷言回覆措辭。斷言只檢查 `expected` 點出的路徑，
`actual` 多出的欄位不算不符：案例只斷言其輸入合法觸及的部分。

這支模組刻意不執行任何 graph，只吃 `expected_output` 與觀察值兩個資料結構。這樣
才能不跑 agent 就對比對邏輯本身寫金絲雀測試；否則「跑完了、全綠」可能只是斷言
沒作用。

## 點路徑斷言

每條斷言是一個扁平字串，例如 `"topic.current.value=每週兩次"`。比巢狀 dict
好讀：不必跟著縮排走四層才找得到值。仍是機器可解析的決定性比對，不是 LLM 評分。

- `field.path=value`：相等比對。`value` 依字面決定型別：`true`/`false` → bool、
  純數字 → int、其餘 → 字串（含中文，不需要引號）。
- `field.path=[a,b,c]`：列表相等比對，順序照寫。
- `field.path[N].sub=value`：`path[N]` 指到 list 的第 N 個元素再往下走。
- `field.path.contains=X`：子字串檢查。`actual` 是字串就直接比；是帶 `value` 鍵的
  dict 就比 `actual["value"]`，所以可以直接指到 `current`，不用多寫一層 `.value`。
  自由文字措辭原則上不斷言，只在結構欄位證明不了「值真的換了」時才用，而且要顯式
  標記，不靠「看起來像子字串」去猜。
- `field.path.exists=true|false`：只斷言「這個路徑有沒有實質的值」，不比對值。
  用在值本身不具決定性（例如 thread id、時間戳）、但存在性正是要測的東西時。
  鍵不存在、值是 `None`、值是空字串算不存在；其餘（含 `0`、`False`、空 list、
  空 dict）算存在。

## `pending_policy_assert`：暫定政策的斷言要跑、要報，不計入 pass/fail

政策還沒定案時，把它寫成硬斷言會讓案例一直紅，也分不清是實作壞了還是政策未定。
這類斷言放 `expected_output.pending_policy_assert`
（`{"policy": str, "asserts": [...], "reason": str}`），用同一套語法跑在最後一輪的
`state` 上，結果進 `CaseComparison.pending_policy_results`，不進 `divergences`，
`passed` 不受影響。政策定案後把斷言移回 `final_assert` 即可。

## `never`：扁平字串列表

- 純事件名：`"form_slots_cleared"` → `{"event": "form_slots_cleared"}`。
- 帶參數：`"field_asked(field=topic,after_turn=4)"` →
  `{"event": "field_asked", "field": "topic", "after_turn": 4}`。參數值同樣依字面
  決定型別。`count=>=3` 用 `partition("=")` 只切第一個 `=`，`count` 拿到 `">=3"`，
  交給 `_parse_count_expr`。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_PATH_SEGMENT_RE = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
_NEVER_RULE_RE = re.compile(r"^(\w+)(?:\((.*)\))?$")


def _parse_value(value_str: str) -> Any:
    """字面值依格式決定型別：`true`/`false` → bool、純數字 → int、
    `[a,b,c]` → list（元素遞迴走同一套規則）、其餘 → 字串原樣（可能是中文，
    也可能是 `">=3"` 這種帶運算子的字串，呼叫端自己決定要不要再解析）。"""
    value_str = value_str.strip()
    if value_str == "true":
        return True
    if value_str == "false":
        return False
    if value_str.startswith("[") and value_str.endswith("]"):
        inner = value_str[1:-1].strip()
        if not inner:
            return []
        return [_parse_value(item.strip()) for item in inner.split(",")]
    if re.fullmatch(r"-?\d+", value_str):
        return int(value_str)
    return value_str


def _parse_path(path_str: str) -> list[Any]:
    """`"topic.superseded[0].from_turn"` → `["topic", "superseded", 0, "from_turn"]`。"""
    segments: list[Any] = []
    for name, idx in _PATH_SEGMENT_RE.findall(path_str):
        segments.append(int(idx) if idx else name)
    return segments


def _navigate(obj: Any, segments: list[Any]) -> tuple[Any, bool]:
    """依路徑段落往下走；任何一步走不到就回 `(None, False)`——跟「這個欄位存在
    但剛好是 None」區分開。"""
    cur = obj
    for seg in segments:
        if isinstance(seg, int):
            if not isinstance(cur, list) or seg >= len(cur):
                return None, False
            cur = cur[seg]
        else:
            if not isinstance(cur, dict) or seg not in cur:
                return None, False
            cur = cur[seg]
    return cur, True


def _text_for_contains_check(actual: Any) -> str | None:
    if isinstance(actual, str):
        return actual
    if isinstance(actual, dict) and isinstance(actual.get("value"), str):
        return actual["value"]
    return None


def _exists(actual: Any, found: bool) -> bool:
    """`.exists` 斷言的存在性判準：鍵不存在、值是 `None`、值是空字串算不存在，
    其餘（含 `0`、`False`、空 list、空 dict）算存在。問的是「有沒有實質的值」，
    不是「值是不是 truthy」。"""
    if not found:
        return False
    if actual is None:
        return False
    if actual == "":
        return False
    return True


def _check_point_path_assertion(assertion: str, state: dict) -> str | None:
    """單條點路徑斷言字串 vs 一輪的 `state`；符合回 `None`，不符回原因字串。"""
    path_str, _, value_str = assertion.partition("=")
    is_contains = path_str.endswith(".contains")
    is_exists = path_str.endswith(".exists")
    if is_contains:
        path_str = path_str[: -len(".contains")]
    elif is_exists:
        path_str = path_str[: -len(".exists")]
    segments = _parse_path(path_str)
    actual, found = _navigate(state, segments)

    if is_exists:
        expected = _parse_value(value_str)
        if not isinstance(expected, bool):
            return f"{assertion}：`.exists` 右手邊必須是 true/false，收到 {value_str!r}"
        actual_exists = _exists(actual, found)
        if actual_exists != expected:
            return (
                f"{assertion}：預期 exists={expected}，實際"
                f"{'存在' if actual_exists else '不存在'}（路徑 {path_str}，值 {actual!r}）"
            )
        return None

    if is_contains:
        if not found:
            return f"{assertion}：實際缺少這個欄位（路徑 {path_str}）"
        haystack = _text_for_contains_check(actual)
        if haystack is None:
            return f"{assertion}：預期內容包含 {value_str!r}，但實際值不是可比對的文字（{actual!r}）"
        if value_str not in haystack:
            return f"{assertion}：預期內容包含 {value_str!r}，實際 {haystack!r}"
        return None

    if not found:
        return f"{assertion}：實際缺少這個欄位（路徑 {path_str}）"
    expected_value = _parse_value(value_str)
    if actual != expected_value:
        return f"{assertion}：預期 {expected_value!r}，實際 {actual!r}"
    return None


def _parse_count_expr(expr: str) -> tuple[str, int]:
    """`">=3"` → `(">=", 3)`。目前只支援 `>=`，案例集裡也只出現這一種。"""
    expr = expr.strip()
    if expr.startswith(">="):
        return ">=", int(expr[2:])
    raise ValueError(f"不支援的 count 運算式：{expr!r}（目前只實作 '>=N'）")


def _parse_never_rule(expr: str) -> dict:
    """`"field_asked(field=main_concern,after_turn=4)"` →
    `{"event": "field_asked", "field": "main_concern", "after_turn": 4}`；
    純事件名（無括號）→ `{"event": name}`。"""
    m = _NEVER_RULE_RE.match(expr.strip())
    if not m:
        raise ValueError(f"無法解析 never 規則：{expr!r}")
    rule: dict = {"event": m.group(1)}
    params_str = m.group(2)
    if params_str:
        for pair in params_str.split(","):
            key, _, val = pair.partition("=")
            rule[key.strip()] = _parse_value(val.strip())
    return rule


@dataclass
class Divergence:
    turn_index: int | None   # None 代表是 final_assert / never 這類跨輪斷言
    kind: str                   # "per_turn.assert" / "per_turn.events" / "per_turn.events_absent"
                                 # / "final_assert" / "never"
    detail: str


@dataclass
class PendingPolicyResult:
    """一個 `pending_policy_assert` 區塊的執行結果，見模組 docstring。不影響
    `CaseComparison.passed`，只回報這些暫定政策斷言現在過不過，供人追蹤。"""

    policy: str
    reason: str
    asserts: list[dict] = field(default_factory=list)  # [{"assertion": str, "passed": bool, "detail": str | None}]


@dataclass
class CaseComparison:
    case_id: str
    passed: bool
    first_divergence_turn: int | None
    divergences: list[Divergence] = field(default_factory=list)
    pending_policy_results: list[PendingPolicyResult] = field(default_factory=list)


def count_assertions(expected_output: dict) -> int:
    """會影響 `passed` 的斷言有幾條。0 條的案例一定通過，不能當成驗過。
    `pending_policy_assert` 不計入 `passed`，所以不算。"""
    per_turn = sum(len(turn.get(key, [])) for turn in expected_output.get("per_turn", [])
                   for key in ("assert", "events", "events_absent"))
    return per_turn + len(expected_output.get("final_assert", [])) + len(expected_output.get("never", []))


def compare_case(case_id: str, expected_output: dict, observations: list[dict]) -> CaseComparison:
    """`observations`：`EvalAdapter.run_case()` 回傳的每輪記錄，形狀
    `{"turn_index": int, "state": {field: {...}}, "events": [{"event": str, ...}]}`。

    回傳所有不符，不是遇到第一個就停。`first_divergence_turn` 取單輪不符裡
    turn_index 最小的那個；跨輪斷言（turn_index 為 `None`）排在最後，因為串連效應
    要從最早的單輪不符開始追。"""
    divergences: list[Divergence] = []
    by_turn = {o["turn_index"]: o for o in observations}

    for expected_turn in expected_output.get("per_turn", []):
        ti = expected_turn["turn"]
        actual_turn = by_turn.get(ti)
        if actual_turn is None:
            divergences.append(Divergence(ti, "per_turn.assert", f"turn {ti}：案例沒有跑到這一輪"))
            continue

        for assertion in expected_turn.get("assert", []):
            reason = _check_point_path_assertion(assertion, actual_turn["state"])
            if reason:
                divergences.append(Divergence(ti, "per_turn.assert", reason))

        actual_event_names = [e["event"] for e in actual_turn["events"]]
        for ev_name in expected_turn.get("events", []):
            if ev_name not in actual_event_names:
                divergences.append(
                    Divergence(ti, "per_turn.events", f"預期事件 {ev_name!r} 沒有發生（實際：{actual_event_names}）")
                )
        for ev_name in expected_turn.get("events_absent", []):
            if ev_name in actual_event_names:
                divergences.append(
                    Divergence(ti, "per_turn.events_absent", f"預期不該發生的事件 {ev_name!r} 卻發生了")
                )

    if "final_assert" in expected_output:
        last_ti = max(by_turn) if by_turn else None
        actual_final_state = by_turn[last_ti]["state"] if last_ti is not None else {}
        for assertion in expected_output["final_assert"]:
            reason = _check_point_path_assertion(assertion, actual_final_state)
            if reason:
                divergences.append(Divergence(last_ti, "final_assert", reason))

    pending_policy_results: list[PendingPolicyResult] = []
    if "pending_policy_assert" in expected_output:
        # 與 final_assert 同一個比對對象（最後一輪的 state），但結果不進
        # divergences，見模組 docstring「pending_policy_assert」段。
        last_ti = max(by_turn) if by_turn else None
        actual_final_state = by_turn[last_ti]["state"] if last_ti is not None else {}
        ppa = expected_output["pending_policy_assert"]
        assert_results = []
        for assertion in ppa.get("asserts", []):
            reason = _check_point_path_assertion(assertion, actual_final_state)
            assert_results.append({"assertion": assertion, "passed": reason is None, "detail": reason})
        pending_policy_results.append(
            PendingPolicyResult(policy=ppa.get("policy", ""), reason=ppa.get("reason", ""), asserts=assert_results)
        )

    all_events_flat: list[tuple[int, dict]] = [
        (o["turn_index"], e) for o in observations for e in o["events"]
    ]
    for never_expr in expected_output.get("never", []):
        never_rule = _parse_never_rule(never_expr)
        ev_name = never_rule["event"]
        after_turn = never_rule.get("after_turn")
        field_filter = never_rule.get("field")
        count_expr = never_rule.get("count")

        matches = [
            (ti, e) for ti, e in all_events_flat
            if e["event"] == ev_name
            and (after_turn is None or ti > after_turn)
            and (field_filter is None or e.get("field") == field_filter)
        ]
        if count_expr is not None:
            op, threshold = _parse_count_expr(count_expr)
            # 事件帶的 count 是「連續發生到這一刻的次數」，取符合的事件裡最大的
            # 那個跟門檻比。
            max_count = max((e.get("count", 1) for _, e in matches), default=0)
            violated = (op == ">=" and max_count >= threshold)
            if violated:
                divergences.append(
                    Divergence(
                        matches[0][0], "never",
                        f"事件 {ev_name!r}（field={field_filter}）連續發生 {max_count} 次，"
                        f"違反 never 規則（count {count_expr}）",
                    )
                )
        elif matches:
            divergences.append(
                Divergence(
                    matches[0][0], "never",
                    f"事件 {ev_name!r}（field={field_filter}, after_turn={after_turn}）"
                    f"發生了 {len(matches)} 次，預期完全不發生",
                )
            )

    turn_divergences = [d.turn_index for d in divergences if d.turn_index is not None]
    first_divergence_turn = min(turn_divergences) if turn_divergences else (
        0 if divergences else None
    )

    return CaseComparison(
        case_id=case_id,
        passed=not divergences,
        first_divergence_turn=first_divergence_turn,
        divergences=divergences,
        pending_policy_results=pending_policy_results,
    )
