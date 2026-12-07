"""`langfuse_sync`：`check_drift()` 的三個方向與方向判斷、`pull()` 的整批中止、
`push()` 的未 commit 檢查。

四個場景都要測：內容不符、本地獨有未 push、Langfuse 獨有、三者皆無。只走訪
`dataset.items` 的實作會對「本地新增、Langfuse 還沒有」完全無感，這組測試守這件事。

不打真的 Langfuse：注入一個假 client，只提供用到的最小介面
（`get_dataset(name).items`，每個 item 有 `id`、`input`、`expected_output`、`metadata`）。
"""
from __future__ import annotations

import json
import subprocess as _sp
from pathlib import Path
from types import SimpleNamespace

from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("langfuse")

from dev.eval import langfuse_sync  # noqa: E402


def _write_cases(tmp_path: Path, items: list[dict]) -> Path:
    cases_path = tmp_path / "cases.v1.json"
    cases_path.write_text(
        json.dumps({"capability": "test", "version": 1, "items": items, "sync": {}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return cases_path


def _fake_client(remote_items: list[SimpleNamespace]):
    dataset = SimpleNamespace(items=remote_items)
    return SimpleNamespace(get_dataset=lambda name: dataset)


@pytest.fixture
def local_item() -> dict:
    return {
        "id": "C-001",
        "input": {"turns": [{"user": "你好"}]},
        "expected_output": {"final_assert": ["status.presence=explicit"]},
        "metadata": {"review_status": "reviewed"},
    }


def test_no_drift_when_local_matches_remote(tmp_path, local_item):
    """三者皆無 → OK。"""
    cases_path = _write_cases(tmp_path, [local_item])
    remote = SimpleNamespace(
        id="C-001", input=local_item["input"],
        expected_output=local_item["expected_output"], metadata=local_item["metadata"],
    )
    client: Any = _fake_client([remote])

    report = langfuse_sync.check_drift(cases_path, client=client, dataset_name="d")
    assert report.ok is True
    assert report.content_mismatched_ids == []
    assert report.input_corrupted_ids == []
    assert report.local_only_ids == []
    assert report.remote_only_ids == []


def test_unpulled_reviewer_edit_is_content_mismatch(tmp_path, local_item):
    """兩邊都有但內容不同 → `content_mismatched_ids`。標註者在介面改了一筆
    `expected_output`、本地沒有 pull；dataset 的更新時間戳抓不到這種情況。"""
    cases_path = _write_cases(tmp_path, [local_item])
    edited_remote = SimpleNamespace(
        id="C-001", input=local_item["input"],
        expected_output={"final_assert": ["status.presence=absent"]},  # 標註者改過，還沒 pull
        metadata=local_item["metadata"],
    )
    client: Any = _fake_client([edited_remote])

    report = langfuse_sync.check_drift(cases_path, client=client, dataset_name="d")
    assert report.ok is False
    assert report.content_mismatched_ids == ["C-001"]
    assert report.input_corrupted_ids == []  # 只有 expected_output 變了，不是資料損壞
    assert report.local_only_ids == []
    assert report.remote_only_ids == []


def test_input_divergence_is_flagged_as_corrupted_subset(tmp_path, local_item):
    """`input` 本身與本地不同：`pull()` 從不覆寫 `input`，這幾乎必然是資料損壞，
    要進 `input_corrupted_ids`（`content_mismatched_ids` 的子集）。"""
    cases_path = _write_cases(tmp_path, [local_item])
    corrupted_remote = SimpleNamespace(
        id="C-001", input={"turns": [{"user": "被打亂的內容"}]},
        expected_output=local_item["expected_output"], metadata=local_item["metadata"],
    )
    client: Any = _fake_client([corrupted_remote])

    report = langfuse_sync.check_drift(cases_path, client=client, dataset_name="d")
    assert report.ok is False
    assert report.content_mismatched_ids == ["C-001"]
    assert report.input_corrupted_ids == ["C-001"]


def test_local_only_case_not_yet_pushed_is_caught(tmp_path, local_item):
    """核心金絲雀：本地加一筆案例、忘了 push。只走訪 `dataset.items` 的實作永遠
    看不到這個方向，`ok` 會錯誤地回報 `True`。"""
    new_case = {
        "id": "C-999", "input": {"turns": []}, "expected_output": {}, "metadata": {},
    }
    cases_path = _write_cases(tmp_path, [local_item, new_case])
    remote = SimpleNamespace(
        id="C-001", input=local_item["input"],
        expected_output=local_item["expected_output"], metadata=local_item["metadata"],
    )
    client: Any = _fake_client([remote])

    report = langfuse_sync.check_drift(cases_path, client=client, dataset_name="d")
    assert report.ok is False
    assert report.local_only_ids == ["C-999"]
    assert report.content_mismatched_ids == []
    assert report.remote_only_ids == []


def test_remote_only_case_not_in_git_is_caught(tmp_path):
    """Langfuse 有、git 沒有：有人繞過 git 在介面建了案例，要人工判斷。獨立標成
    `remote_only_ids`，呼叫端才不會誤以為「需要 pull」。"""
    cases_path = _write_cases(tmp_path, [])
    remote = SimpleNamespace(id="C-999", input={}, expected_output={}, metadata={})
    client: Any = _fake_client([remote])

    report = langfuse_sync.check_drift(cases_path, client=client, dataset_name="d")
    assert report.ok is False
    assert report.remote_only_ids == ["C-999"]
    assert report.content_mismatched_ids == []
    assert report.local_only_ids == []


# ── pull()：input 被改就整批中止 ─────────────────────────────────────

def _fake_client_with_meta(remote_items: list[SimpleNamespace]):
    """pull() 另外要 `dataset.updated_at.isoformat()`"""
    dataset = SimpleNamespace(items=remote_items, updated_at=datetime(2026, 9, 22, tzinfo=UTC))
    return SimpleNamespace(get_dataset=lambda name: dataset)


def test_pull_aborts_without_writing_when_turns_were_reordered(tmp_path):
    """反面驗證：turns 順序被打亂 → 整批中止、檔案一個 byte 都不變"""
    local = {
        "id": "C-001",
        "input": {"turns": [{"user": "第一句"}, {"user": "第二句"}]},
        "expected_output": {"final_assert": ["a"]},
        "metadata": {"review_status": "unreviewed"},
    }
    untouched = {
        "id": "C-002",
        "input": {"turns": [{"user": "別的"}]},
        "expected_output": {"final_assert": ["b"]},
        "metadata": {"review_status": "unreviewed"},
    }
    cases_path = _write_cases(tmp_path, [local, untouched])
    before = cases_path.read_bytes()

    remote = [
        SimpleNamespace(
            id="C-001",
            input={"turns": [{"user": "第二句"}, {"user": "第一句"}]},  # 順序被打亂
            expected_output={"final_assert": ["標註者改的答案"]},
            metadata={"review_status": "reviewed"},
        ),
        # 另一筆是合法的標註編輯——整批中止時它也不能被寫進去
        SimpleNamespace(
            id="C-002",
            input=untouched["input"],
            expected_output={"final_assert": ["b2"]},
            metadata={"review_status": "reviewed"},
        ),
    ]
    client: Any = _fake_client_with_meta(remote)

    with pytest.raises(langfuse_sync.InputDivergedError) as exc:
        langfuse_sync.pull(cases_path, client=client, dataset_name="t")

    assert exc.value.item_ids == ["C-001"]
    assert cases_path.read_bytes() == before, "中止時不能部分寫入"


def test_pull_writes_back_when_only_answers_changed(tmp_path, local_item):
    """正面：input 相同、只有答案變了 → 正常寫回"""
    cases_path = _write_cases(tmp_path, [local_item])
    remote = [SimpleNamespace(
        id=local_item["id"],
        input=local_item["input"],
        expected_output={"final_assert": ["status.presence=implicit"]},
        metadata={"review_status": "reviewed"},
    )]
    client: Any = _fake_client_with_meta(remote)

    result = langfuse_sync.pull(cases_path, client=client, dataset_name="t")

    assert result["pulled_items"] == ["C-001"]
    written = json.loads(cases_path.read_text(encoding="utf-8"))
    assert written["items"][0]["expected_output"] == {"final_assert": ["status.presence=implicit"]}
    assert written["items"][0]["input"] == local_item["input"], "input 永遠不從 Langfuse 覆寫"


# ── check_drift 的方向判斷 ─────────────────────────────────────────────
# 基準是「上次 push 時的 git 版本」，記在 Langfuse dataset metadata。
# 用真的暫存 git repo，不 mock git：方向判斷的正確性取決於 `git show` 讀到的內容。



def _git_repo_with_cases(tmp_path: Path, items: list[dict]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _sp.run(["git", "init", "-q"], cwd=repo, check=True)
    _sp.run(["git", "config", "user.email", "test@example.org"], cwd=repo, check=True)
    _sp.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    cases = repo / "cases.v1.json"
    cases.write_text(json.dumps({"capability": "t", "version": 1, "items": items, "sync": {}},
                                ensure_ascii=False), encoding="utf-8")
    _sp.run(["git", "add", "."], cwd=repo, check=True)
    _sp.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    sha = _sp.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    return cases, sha


def _remote(item: dict, **override) -> SimpleNamespace:
    d = {"id": item["id"], "input": item["input"], "expected_output": item["expected_output"],
         "metadata": item["metadata"]}
    d.update(override)
    return SimpleNamespace(**d)


def _client_with_base(remote_items, sha, rel="cases.v1.json"):
    dataset = SimpleNamespace(items=remote_items, metadata={"pushed_git_commit": sha, "pushed_cases_path": rel})
    return SimpleNamespace(get_dataset=lambda name: dataset)


def _commit_edit(cases: Path, new_expected: dict):
    data = json.loads(cases.read_text(encoding="utf-8"))
    data["items"][0]["expected_output"] = new_expected
    cases.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _sp.run(["git", "commit", "-qam", "edit"], cwd=cases.parent, check=True)


def test_direction_git_ahead_means_safe_to_push(tmp_path, local_item):
    """git 在上次 push 之後改了、Langfuse 仍是基準 → 可 push"""
    cases, sha = _git_repo_with_cases(tmp_path, [local_item])
    _commit_edit(cases, {"final_assert": ["git 新版"]})
    remote = [_remote(local_item)]  # Langfuse 仍是 push 時的內容
    client: Any = _client_with_base(remote, sha)

    rep = langfuse_sync.check_drift(cases, client=client, dataset_name="t")

    assert rep.git_ahead_ids == ["C-001"]
    assert not rep.remote_edited_ids and not rep.both_changed_ids


def test_direction_remote_edited_means_pull_first_not_push(tmp_path, local_item):
    """反面：有人在介面改了一筆、git 沒動 → 必須判成「先 pull」，不能是「可 push」"""
    cases, sha = _git_repo_with_cases(tmp_path, [local_item])
    remote = [_remote(local_item, expected_output={"final_assert": ["標註者改的"]})]
    client: Any = _client_with_base(remote, sha)

    rep = langfuse_sync.check_drift(cases, client=client, dataset_name="t")

    assert rep.remote_edited_ids == ["C-001"]
    assert rep.git_ahead_ids == [], "被判成可 push 就會把人工標註蓋掉"


def test_direction_both_changed_means_stop(tmp_path, local_item):
    """兩邊都在上次 push 之後改了 → 停下人工處理"""
    cases, sha = _git_repo_with_cases(tmp_path, [local_item])
    _commit_edit(cases, {"final_assert": ["git 新版"]})
    remote = [_remote(local_item, expected_output={"final_assert": ["標註者改的"]})]
    client: Any = _client_with_base(remote, sha)

    rep = langfuse_sync.check_drift(cases, client=client, dataset_name="t")

    assert rep.both_changed_ids == ["C-001"]
    assert not rep.git_ahead_ids and not rep.remote_edited_ids


def test_direction_unknown_without_base(tmp_path, local_item):
    """舊 dataset 沒有記 push 時的 commit → 方向不明，不能亂猜"""
    cases = _write_cases(tmp_path, [local_item])
    remote = [_remote(local_item, expected_output={"final_assert": ["x"]})]
    client: Any = _fake_client(remote)

    rep = langfuse_sync.check_drift(cases, client=client, dataset_name="t")

    assert rep.direction_unknown_ids == ["C-001"]


def test_push_refuses_uncommitted_cases(tmp_path, local_item):
    """案例檔有未 commit 的變更 → push 在碰 Langfuse 前就拒絕"""
    cases, _ = _git_repo_with_cases(tmp_path, [local_item])
    cases.write_text(cases.read_text(encoding="utf-8") + " ", encoding="utf-8")
    called: list[str] = []
    client: Any = SimpleNamespace(
        create_dataset=lambda **_k: called.append("create_dataset"),
        create_dataset_item=lambda **_k: called.append("create_dataset_item"),
        get_dataset=lambda name: called.append("get_dataset"),
    )

    with pytest.raises(langfuse_sync.UncommittedCasesError):
        langfuse_sync.push(cases, client=client, dataset_name="t")
    assert not called, "應在連 Langfuse 之前就擋下"
