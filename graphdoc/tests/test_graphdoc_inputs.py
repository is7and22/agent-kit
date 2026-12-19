"""輸入指紋：改了會影響 agent 的東西，印證就過期；改別的不過期。

虛構 agent 寫在 tmp 的 git repo 裡，facts 進版控。測試在第一個 commit「跑過」，改一個檔、重產 facts、
再 commit 一次，看印證檔怎麼說。每一類輸入一條。
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from dev.graphdoc import evidence_cli
from dev.graphdoc.check import generate
from dev.graphdoc.inputs import kit_digest   # conftest 換成假值之前的那一支
from dev.graphdoc.project import load_project

FILES = {
    "README.md": "說明\n",
    "ak_agent/__init__.py": "",
    "ak_agent/docs.py": (
        "from pathlib import Path\n"
        "from dev.graphdoc import GraphDocProject\n"
        "from ak_agent.graph import build\n"
        "PROJECT = GraphDocProject(slug='ak', config_path=Path(__file__).parent / 'graphdoc.toml', build_agent=build)\n"),
    "ak_agent/graph.py": (
        "import importlib\n"
        "from typing import TypedDict\n"
        "from langgraph.graph import START, StateGraph\n"
        "from . import nodes\n"
        "class S(TypedDict):\n    x: str\n"
        "def build():\n"
        "    g = StateGraph(S)\n"
        "    g.add_node('work', nodes.work)\n"
        "    g.add_node('late', importlib.import_module('ak_' + 'plugin').late)\n"   # 靜態的 import 看不到
        "    g.add_edge(START, 'work')\n    g.add_edge('work', 'late')\n"
        "    return g.compile()\n"),
    "ak_agent/nodes.py": (
        "import dev.akfake\n"
        "def work(state):\n"
        "    from ak_shared.util import clean\n"   # 函式裡的 import，而且是另一個最上層套件
        "    return {'x': clean(state['x'])}\n"),
    "ak_agent/unused.py": "X = 1\n",
    "ak_agent/graphdoc.toml": (
        "title = '虛構'\nnode_labels = 'labels.toml'\nextra_inputs = ['../data', '../lock.txt']\n"
        "prompt_files = [{ path = 'p/ak.system.prompt' }]\n"),
    "ak_agent/labels.toml": "[nodes.work]\nlabel = '做事'\n[nodes.late]\nlabel = '收尾'\n",
    "ak_agent/p/ak.system.prompt": "你是虛構助手。\n",
    "ak_plugin.py": "def late(state):\n    return {}\n",
    "ak_shared/__init__.py": "",
    "ak_shared/util.py": "def clean(x):\n    return x\n",
    "data/a/rules.json": "{}\n",
    "lock.txt": "v1\n",
    "dev/akfake/__init__.py": "",
    "dev/akfake/reply.prompt": "虛構 kit 的提示詞\n",
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _forget() -> None:
    for name in [n for n in sys.modules if n.startswith("ak_") or n == "dev.akfake"]:
        del sys.modules[name]
    vars(sys.modules["dev"]).pop("akfake", None)
    importlib.invalidate_caches()


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("dev.graphdoc.inputs.kit_digest", kit_digest)
    yield
    _forget()


def _write(root: Path) -> Path:
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _facts(root: Path) -> dict[str, Any]:
    with pytest.MonkeyPatch.context() as m:
        m.syspath_prepend(str(root))
        _forget()
        _, text, facts = generate(load_project("ak_agent.docs:PROJECT"))
    (root / "ak.facts.json").write_text(text, encoding="utf-8")
    return facts


def _commit(root: Path) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "--allow-empty", "-m", "x")
    return _git(root, "rev-parse", "HEAD")


def _evidence(root: Path, ran_at: str, now: str) -> dict[str, Any]:
    out = root.parent / "out"
    report = root.parent / "report.json"
    report.write_text(json.dumps({"run_at": "2026-01-02T00:00:00+00:00", "commit": ran_at, "results": [
        {"id": "c", "passed": True, "checkpoints": ["state_management"], "assertions": 1}]}), encoding="utf-8")
    assert evidence_cli.run(["--facts", str(root / "ak.facts.json"), "--eval", str(report),
                             "--out", str(out), "--commit", now]) == 0
    return json.loads((out / "ak.evidence.json").read_text(encoding="utf-8"))


def _item(evidence: dict[str, Any]) -> dict[str, Any]:
    return next(i for i in evidence["items"] if i["checkpoint"] == "state_management")


@pytest.mark.parametrize(("changed", "stale"), [
    ("README.md", False),
    ("ak_agent/unused.py", False),
    ("ak_agent/nodes.py", True),
    ("ak_agent/graph.py", True),
    ("ak_shared/util.py", True),
    ("ak_plugin.py", True),
    ("ak_agent/p/ak.system.prompt", True),
    ("ak_agent/graphdoc.toml", True),
    ("ak_agent/labels.toml", True),
    ("data/a/rules.json", True),
    ("lock.txt", True),
    ("dev/akfake/reply.prompt", True),
])
def test_only_agent_inputs_make_evidence_stale(tmp_path: Path, changed: str, stale: bool) -> None:
    root = _write(tmp_path / "repo")
    _git(tmp_path, "init", str(root))
    before = _facts(root)["inputs_fingerprint"]
    ran_at = _commit(root)
    with (root / changed).open("a", encoding="utf-8") as f:
        f.write("# 改了一行\n")
    after = _facts(root)["inputs_fingerprint"]
    evidence = _evidence(root, ran_at, _commit(root))
    item = _item(evidence)
    assert (before != after, item["stale"], item["status"]) == (stale, stale, "verified")
    assert (evidence["inputs_fingerprint"], item["latest"]["inputs_fingerprint"]) == (after, before)


def test_two_checkouts_have_the_same_fingerprint(tmp_path: Path) -> None:
    one, two = _facts(_write(tmp_path / "a")), _facts(_write(tmp_path / "deeper" / "b"))
    assert one["inputs"] == two["inputs"] and one["inputs_fingerprint"] == two["inputs_fingerprint"]
    assert str(tmp_path) not in json.dumps(one["inputs"])


def test_facts_without_fingerprint_fall_back_to_commit(tmp_path: Path) -> None:
    """結果跑的那一版 facts 還沒有指紋：換了 commit 就過期，跟以前一樣。"""
    root = _write(tmp_path / "repo")
    _git(tmp_path, "init", str(root))
    facts = _facts(root)
    old = {k: v for k, v in facts.items() if not k.startswith("inputs")}
    (root / "ak.facts.json").write_text(json.dumps(old), encoding="utf-8")
    ran_at = _commit(root)
    same = _evidence(root, ran_at, ran_at)
    assert not _item(same)["stale"] and same["inputs_fingerprint"] is None
    _facts(root)
    assert _item(_evidence(root, ran_at, _commit(root)))["stale"]


def test_dirty_run_is_stale_even_when_inputs_match(tmp_path: Path) -> None:
    root = _write(tmp_path / "repo")
    _git(tmp_path, "init", str(root))
    _facts(root)
    sha = _commit(root)
    assert _item(_evidence(root, f"{sha}-dirty", sha))["stale"]


def test_missing_extra_input_is_an_error(tmp_path: Path) -> None:
    root = _write(tmp_path / "repo")
    (root / "lock.txt").unlink()
    with pytest.raises(FileNotFoundError, match="lock.txt"):
        _facts(root)
