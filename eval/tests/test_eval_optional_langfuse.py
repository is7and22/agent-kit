"""`[langfuse]` 是選用安裝：沒裝時 `import dev.eval` 與其他模組都要成功，只有
`langfuse_sync`、`langfuse_experiment` 本身可以失敗，而且訊息要指出怎麼裝。"""
from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator

import pytest

_CORE_MODULES = (
    "dev.eval",
    "dev.eval.canonicalize",
    "dev.eval.cases",
    "dev.eval.comparator",
    "dev.eval.events",
    "dev.eval.harness",
    "dev.eval.ports",
    "dev.eval.run_tag",
)
_OPTIONAL_MODULES = ("dev.eval.langfuse_sync", "dev.eval.langfuse_experiment")


@pytest.fixture
def without_langfuse(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`sys.modules["langfuse"] = None` 讓 `import langfuse` 丟 ImportError，並清掉
    已載入的 `dev.eval*`，強迫重新 import。monkeypatch 結束時還原。"""
    for name in list(sys.modules):
        if name == "dev.eval" or name.startswith("dev.eval.") or name.startswith("langfuse"):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "langfuse", None)
    yield


@pytest.mark.usefixtures("without_langfuse")
@pytest.mark.parametrize("module", _CORE_MODULES)
def test_core_modules_import_without_langfuse(module: str) -> None:
    importlib.import_module(module)


@pytest.mark.usefixtures("without_langfuse")
@pytest.mark.parametrize("module", _OPTIONAL_MODULES)
def test_optional_modules_fail_with_install_hint(module: str) -> None:
    with pytest.raises(ImportError, match=r"請安裝 dev-eval\[langfuse\]"):
        importlib.import_module(module)
