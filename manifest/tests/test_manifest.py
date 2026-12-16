"""驗收 1–3：產生、驗證、version 穩定、schema 與型別一致。"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from manifest_sample import LABELS, build_graph
from pydantic import ValidationError

from dev.manifest import (
    Manifest,
    build_manifest,
    compute_version,
    generate_schema,
    load_schema,
    make_manifest,
    validate_manifest,
)
from dev.manifest.labels import parse_label_file
from dev.manifest.schema import render_schema, schema_path


def _build(labels_path: Path, **overrides: Any) -> Manifest:
    kwargs: dict[str, Any] = {
        "labels": labels_path,
        "id": "demo",
        "name": "示範",
        "examples": ["問一題", "再問一題"],
        "outcomes": [{"id": "answered", "label": "已回答"}, {"id": "skipped", "label": "略過"}],
    }
    kwargs.update(overrides)
    return build_manifest(build_graph(), **kwargs)


def _doc(labels_path: Path) -> dict[str, Any]:
    return _build(labels_path).to_json()


# ── 驗收 1 ──────────────────────────────────────────────────────────


def test_build_matches_graph_and_labels(labels_path: Path) -> None:
    doc = _doc(labels_path)
    jsonschema.validate(doc, load_schema())
    assert doc["schemaVersion"] == 3   # 3 版加了領域層與技術層的欄位
    assert doc["groups"] == [{"id": "intake", "label": "接收"}, {"id": "answer", "label": "回答"}]
    assert {n["id"]: n["metadata"] for n in doc["nodes"]} == {
        "classify": {"label": "判斷問題", "domain": "通用", "group": "intake"},
        "reply": {"label": "回覆", "domain": "通用", "group": "answer", "emits": ["user"]},
    }
    edges = {(e["source"], e["target"]): e for e in doc["edges"]}
    assert edges[("__start__", "classify")] == {"source": "__start__", "target": "classify", "conditional": False}
    assert edges[("classify", "reply")] == {
        "source": "classify",
        "target": "reply",
        "conditional": True,
        "data": {"label": "要回覆嗎？"},
    }
    assert edges[("classify", "__end__")]["conditional"] is True
    assert edges[("reply", "__end__")]["conditional"] is False
    assert doc["examples"] == ["問一題", "再問一題"]
    assert doc["outcomes"] == [{"id": "answered", "label": "已回答"}, {"id": "skipped", "label": "略過"}]


def _bad_missing_field(doc: dict[str, Any]) -> None:
    del doc["nodes"][0]["metadata"]["label"]


def _bad_group_name_in_node(doc: dict[str, Any]) -> None:
    doc["nodes"][0]["metadata"]["group"] = "接收"  # 分組名稱塞進節點，不是分組 id


def _bad_unlabeled_conditional(doc: dict[str, Any]) -> None:
    for edge in doc["edges"]:
        if edge["conditional"]:
            edge.pop("data")


def _bad_missing_top(doc: dict[str, Any]) -> None:
    del doc["name"]


def _bad_extra_field(doc: dict[str, Any]) -> None:
    doc["nodes"][0]["metadata"]["groupLabel"] = "接收"


def _bad_dangling_edge(doc: dict[str, Any]) -> None:
    doc["edges"][0]["target"] = "nowhere"


@pytest.mark.parametrize(
    "breaker",
    [
        _bad_missing_field,
        _bad_group_name_in_node,
        _bad_unlabeled_conditional,
        _bad_missing_top,
        _bad_extra_field,
        _bad_dangling_edge,
    ],
)
def test_invalid_manifests_are_rejected(labels_path: Path, breaker: Any) -> None:
    doc = _doc(labels_path)
    breaker(doc)
    with pytest.raises((ValidationError, ValueError)):
        validate_manifest(doc)


def test_json_schema_rejects_structural_mistakes(labels_path: Path) -> None:
    """純結構的錯（少欄位、多欄位、條件邊沒標）JSON Schema 本身就擋：別的 repo 的前端只拿得到 schema。"""
    for breaker in (_bad_missing_field, _bad_unlabeled_conditional, _bad_missing_top, _bad_extra_field):
        doc = _doc(labels_path)
        breaker(doc)
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(doc, load_schema())


def test_build_refuses_undeclared_nodes(tmp_path: Path) -> None:
    path = tmp_path / "node_labels.toml"
    path.write_text(LABELS.replace('[nodes.reply]\nlabel = "回覆"\ndomain = "通用"\ngroup = "answer"\nemits = ["user"]\n', ""))
    with pytest.raises(ValueError, match="reply"):
        _build(path)


def test_build_refuses_unknown_group(tmp_path: Path) -> None:
    path = tmp_path / "node_labels.toml"
    path.write_text(LABELS.replace('group = "answer"', 'group = "回答"'))
    with pytest.raises(ValueError):
        _build(path)


def test_hand_made_manifest_is_validated() -> None:
    """不用 LangGraph 的 agent 自己組，同樣要過驗證；給錯的 version 被拒。"""
    data = {
        "id": "plain",
        "name": "自組",
        "groups": [],
        "nodes": [{"id": "only", "metadata": {"label": "唯一一步"}}],
        "edges": [{"source": "__start__", "target": "only", "conditional": False}],
        "examples": [],
    }
    manifest = make_manifest(data)
    assert manifest.version == compute_version(data)
    with pytest.raises(ValueError):
        make_manifest({**data, "version": "0000000000000000"})


# ── 驗收 2 ──────────────────────────────────────────────────────────


def _shuffled(doc: dict[str, Any], seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    out = copy.deepcopy(doc)
    for key in ("groups", "nodes", "edges", "outcomes"):
        rng.shuffle(out[key])
    for node in out["nodes"]:
        items = list(node["metadata"].items())
        rng.shuffle(items)
        node["metadata"] = dict(items)
    items = list(out.items())
    rng.shuffle(items)
    return dict(items)


def test_version_is_stable_under_reordering(labels_path: Path) -> None:
    doc = _doc(labels_path)
    for seed in range(5):
        assert compute_version(_shuffled(doc, seed)) == doc["version"]
    # 同一份輸入建兩次也一樣
    assert _build(labels_path).version == doc["version"]
    # 標籤檔裡的鍵順序不影響
    reordered = labels_path.parent / "reordered.toml"
    blocks = LABELS.split("\n\n")
    reordered.write_text("\n\n".join(reversed(blocks)) + "\n", encoding="utf-8")
    assert _build(reordered).version == doc["version"]


def test_version_changes_with_label_example_and_outcome(labels_path: Path) -> None:
    base = _build(labels_path).version

    relabeled = labels_path.parent / "relabeled.toml"
    relabeled.write_text(LABELS.replace('label = "回覆"', 'label = "回覆使用者"'), encoding="utf-8")
    assert _build(relabeled).version != base

    assert _build(labels_path, examples=["問一題", "換一題"]).version != base
    assert _build(labels_path, outcomes=[{"id": "answered", "label": "已回答"}]).version != base


def test_version_ignores_absent_versus_none() -> None:
    """空欄位處理：沒寫的選填欄與明寫 null 算同一份內容。"""
    data = {
        "id": "plain",
        "name": "自組",
        "groups": [],
        "nodes": [{"id": "only", "metadata": {"label": "唯一一步"}}],
        "edges": [],
        "examples": [],
    }
    with_none = copy.deepcopy(data)
    with_none["nodes"][0]["metadata"]["domain"] = None
    assert compute_version(data) == compute_version(with_none)


# ── 驗收 3 ──────────────────────────────────────────────────────────


def test_shipped_schema_matches_python_types() -> None:
    """型別是唯一的手寫來源；改了型別沒重產 schema 檔（或手改了 schema 檔）這支紅。

    重產：`uv run python -m dev.manifest.schema --write`
    """
    shipped = schema_path().read_text(encoding="utf-8")
    assert shipped == render_schema(), "manifest.schema.json 與 Python 型別不一致，請重產"
    assert json.loads(shipped) == generate_schema()


def test_schema_and_types_agree_on_samples(labels_path: Path) -> None:
    """同一批好與壞的文件，schema 與型別判斷相同（跨欄位檢查只在型別那邊，不列在這裡）。"""
    schema = load_schema()
    good = _doc(labels_path)
    samples = [good]
    for breaker in (_bad_missing_field, _bad_unlabeled_conditional, _bad_missing_top, _bad_extra_field):
        doc = copy.deepcopy(good)
        breaker(doc)
        samples.append(doc)
    for doc in samples:
        schema_ok = jsonschema.Draft202012Validator(schema).is_valid(doc)
        try:
            Manifest.model_validate(doc)
            types_ok = True
        except ValidationError:
            types_ok = False
        assert schema_ok == types_ok, doc


def test_label_file_parse_is_shared_with_graphdoc() -> None:
    """graphdoc 讀同一支解析：新欄位（emits）不會讓 graphdoc 的舊形狀多出鍵。"""
    import tomllib

    from dev.graphdoc.labels import parse_labels

    data = tomllib.loads(LABELS)
    parsed = parse_label_file(data, "node_labels.toml")
    assert parsed.nodes["reply"]["emits"] == ["user"]
    legacy = parse_labels(data, "node_labels.toml")
    assert legacy is not None


# ── 開放出口：schemaVersion 1 → 2 ───────────────────────────────────


def _hand_made(schema_version: int | None, **meta: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"id": "demo", "name": "示範", "nodes": [{"id": "a", "metadata": {"label": "甲", **meta}}]}
    if schema_version is not None:
        data["schemaVersion"] = schema_version
    return {**data, "version": compute_version(data)}


def test_old_manifest_without_new_field_still_validates() -> None:
    """存檔裡的 1 版（沒有 open_exit）照樣過 schema 與型別。"""
    old = _hand_made(1)
    jsonschema.validate(old, load_schema())
    assert validate_manifest(old).schema_version == 1


def test_open_exit_marks_a_node_and_needs_version_2() -> None:
    new = _hand_made(2, open_exit=True)
    jsonschema.validate(new, load_schema())
    assert validate_manifest(new).nodes[0].metadata.open_exit is True
    assert make_manifest({k: v for k, v in new.items() if k != "schemaVersion"}).schema_version == 3   # 新產的一律帶目前版號
    with pytest.raises(ValidationError, match="open_exit"):
        validate_manifest(_hand_made(1, open_exit=True))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_hand_made(1, open_exit=True), load_schema())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_hand_made(2, open_exit=False), load_schema())
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_hand_made(4), load_schema())   # 還沒有的版本（3 版已經有了）
