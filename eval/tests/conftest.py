"""eval 測試共用的 fixture。"""
from __future__ import annotations

from collections.abc import Iterator

import pytest
from loguru import logger


@pytest.fixture
def caplog(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """dev.eval 用 loguru 記 log；把 loguru 接到 pytest 的 caplog，測試才斷言得到 warning。"""
    handler_id = logger.add(caplog.handler, format="{message}", level=0)
    yield caplog
    logger.remove(handler_id)
