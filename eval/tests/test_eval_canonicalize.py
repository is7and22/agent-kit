"""`dev.eval.canonicalize`——純函式，直接測。

見模組 docstring：dict 鍵一律排序；只有 `SORTABLE_ASSERTION_LIST_KEYS` 底下的
list 排序，其餘（尤其 `turns`/`per_turn`）順序保持原樣。這批測試釘住這個邊界
——之後有人想把它「簡化」成一律排序 list，這裡會紅。
"""
from __future__ import annotations

import pytest

from dev.eval.canonicalize import canonical_hash, canonicalize


def test_dict_keys_are_sorted_regardless_of_nesting():
    value = {"b": 1, "a": {"z": 1, "y": 2}}
    assert list(canonicalize(value).keys()) == ["a", "b"]
    assert list(canonicalize(value)["a"].keys()) == ["y", "z"]


@pytest.mark.parametrize("key", ["final_assert", "never", "assert", "events", "events_absent", "asserts"])
def test_sortable_assertion_lists_get_sorted(key):
    assert canonicalize({key: ["z", "a", "m"]})[key] == ["a", "m", "z"]


def test_turns_sequence_is_preserved_not_sorted():
    """`input.turns` 是對話的真實順序——這是 canonicalizer 唯一不能碰的東西，
    見模組 docstring「為什麼是明確列舉」。"""
    value = {"turns": [{"content": "B"}, {"content": "A"}]}
    assert [t["content"] for t in canonicalize(value)["turns"]] == ["B", "A"]


def test_per_turn_list_sequence_is_preserved_even_though_it_carries_turn_numbers():
    """`per_turn` 帶 `turn` 編號，但列表順序本身仍是輸入的一部分，不能被排序
    掉——只有每個 turn 底下的 `assert`/`events` 才該排序。"""
    value = {"per_turn": [{"turn": 5, "assert": ["z", "a"]}, {"turn": 1, "assert": ["y"]}]}
    result = canonicalize(value)
    assert [t["turn"] for t in result["per_turn"]] == [5, 1]
    assert result["per_turn"][0]["assert"] == ["a", "z"]


def test_unrelated_list_keys_are_left_untouched():
    """不在允許清單裡的 list key（例如虛構的 `attributions`）不該被排序——
    明確列舉，不是啟發式，見模組 docstring。"""
    value = {"attributions": ["staff_entered", "user_stated", "third_party_stated"]}
    assert canonicalize(value)["attributions"] == [
        "staff_entered", "user_stated", "third_party_stated",
    ]


def test_canonical_hash_is_stable_across_key_and_sortable_list_sequence():
    a = {"final_assert": ["b=2", "a=1"], "meta": {"x": 1, "y": 2}}
    b = {"meta": {"y": 2, "x": 1}, "final_assert": ["a=1", "b=2"]}
    assert canonical_hash(a) == canonical_hash(b)


def test_canonical_hash_differs_when_turns_sequence_differs():
    """跟上一條相反：`turns` 這種不可排序的 list 順序不同，雜湊必須不同——
    這是偵測資料損壞（例如對話輪次被打亂）的前提，見模組 docstring。"""
    a = {"input": {"turns": [{"content": "A"}, {"content": "B"}]}}
    b = {"input": {"turns": [{"content": "B"}, {"content": "A"}]}}
    assert canonical_hash(a) != canonical_hash(b)
