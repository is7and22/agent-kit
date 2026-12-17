"""`dev.infra.submit`：行程內轉接與 Celery 轉接（eager 模式），以及 autoconfig 的 `SUBMIT_BACKEND`。"""

from __future__ import annotations

from typing import Any

import pytest

from dev.contracts.submit import TaskSubmitter
from dev.infra.autoconfig import InfraConfigError, autoconfigure, resolve_settings
from dev.infra.submit import CelerySubmitter, InProcessSubmitter

_OFF = {"disable": {"llm", "mcp", "checkpointer", "jwt", "log"}}


def test_in_process_runs_the_task_with_params() -> None:
    got: list[dict[str, Any]] = []
    submitter = InProcessSubmitter({"digest.build": lambda **kw: got.append(kw)})
    assert isinstance(submitter, TaskSubmitter)
    task_id = submitter.submit("digest.build", {"thread_id": "t-1", "n": 2}, queue="batch")
    assert got == [{"thread_id": "t-1", "n": 2}]
    assert submitter.submitted == [(task_id, "digest.build", {"thread_id": "t-1", "n": 2}, "batch")]


def test_in_process_rejects_unknown_and_async() -> None:
    with pytest.raises(KeyError, match="digest.build"):
        InProcessSubmitter({"digest.build": lambda: None}).submit("other")

    async def job() -> None: ...

    with pytest.raises(TypeError):
        InProcessSubmitter({"job": job})


def test_celery_eager_runs_the_task() -> None:
    celery = pytest.importorskip("celery")
    app = celery.Celery("test-app", broker="memory://", backend="cache+memory://")
    app.conf.task_always_eager = True
    got: list[dict[str, Any]] = []

    @app.task(name="digest.build")
    def build(**kwargs: Any) -> str:
        got.append(kwargs)
        return "done"

    submitter = CelerySubmitter(app, queues={"batch": "q-batch"})
    assert isinstance(submitter, TaskSubmitter)
    task_id = submitter.submit("digest.build", {"thread_id": "t-1"}, queue="batch")
    assert got == [{"thread_id": "t-1"}]
    assert task_id


def test_celery_unregistered_task_is_sent_by_name() -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    class _Result:
        id = "abc"

    class _App:
        tasks: dict[str, Any] = {}

        def send_task(self, name: str, **options: Any) -> _Result:
            sent.append((name, options))
            return _Result()

    submitter = CelerySubmitter(_App(), queues={"batch": "q-batch"})  # type: ignore[arg-type]
    assert submitter.submit("remote.job", {"x": 1}, queue="batch") == "abc"
    assert submitter.submit("remote.job", queue="other") == "abc"
    assert sent == [("remote.job", {"kwargs": {"x": 1}, "queue": "q-batch"}), ("remote.job", {"kwargs": {}, "queue": "other"})]


def test_submit_is_off_unless_configured() -> None:
    settings = resolve_settings({}, **_OFF)
    assert "submit" not in settings.parts
    assert "submit" not in settings.table()


async def test_autoconfig_in_process_submitter() -> None:
    got: list[dict[str, Any]] = []
    async with autoconfigure(env={"SUBMIT_BACKEND": "inprocess"}, submit_handlers={"j": lambda **kw: got.append(kw)}, **_OFF) as infra:
        assert isinstance(infra.submitter, InProcessSubmitter)
        infra.submitter.submit("j", {"a": 1})
        assert "submit" in infra.settings.table()
    assert got == [{"a": 1}]


async def test_autoconfig_celery_submitter_masks_broker() -> None:
    pytest.importorskip("celery")
    env = {
        "SUBMIT_BACKEND": "celery",
        "CELERY_BROKER_URL": "redis://:broker-pw-123@queue.example.org:6379/0",
        "SUBMIT_QUEUES": "batch=q-batch, live=q-live",
    }
    async with autoconfigure(env=env, **_OFF) as infra:
        assert isinstance(infra.submitter, CelerySubmitter)
        table = infra.settings.table()
    assert "broker-pw-123" not in table
    assert "batch=q-batch,live=q-live" in table


async def test_given_submitter_returned_as_is() -> None:
    mine = InProcessSubmitter({})
    async with autoconfigure(env={"SUBMIT_BACKEND": "celery"}, submitter=mine, **_OFF) as infra:
        assert infra.submitter is mine
        assert infra.settings.parts["submit"].source == "引用端物件"


def test_submit_config_errors_listed() -> None:
    with pytest.raises(InfraConfigError) as e:
        resolve_settings({"SUBMIT_BACKEND": "celery", "SUBMIT_QUEUES": "bad"}, **_OFF)
    assert "CELERY_BROKER_URL" in e.value.missing
    assert any("SUBMIT_QUEUES" in x for x in e.value.invalid)
    with pytest.raises(InfraConfigError, match="SUBMIT_BACKEND"):
        resolve_settings({"SUBMIT_BACKEND": "kafka"}, **_OFF)
    assert "submit" not in resolve_settings({"SUBMIT_BACKEND": "inprocess"}, disable={*_OFF["disable"], "submit"}).parts
