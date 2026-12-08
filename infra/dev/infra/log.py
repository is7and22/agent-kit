"""log 接線：服務 logger 設等級，並把 loguru 轉進標準 logging。

agent-kit 自己用 loguru 記 log，預設只印到 stderr，不經標準 logging 的 handler
（例：呼叫端在 root logger 掛的 OTLP handler）。`bridge_loguru()` 把它轉進
`<服務 logger>.kit`，跟服務自己的 log 走同一條路。

logger 名稱由呼叫端給，本模組不讀環境變數、不掛 handler：送去哪裡是呼叫端的事。

    log = configure_logging("my_service")
    log.info("started")
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from loguru import logger as loguru_logger

if TYPE_CHECKING:
    from loguru import Message


def configure_logging(
    name: str,
    *,
    level: int | str = logging.INFO,
    bridge: bool = True,
) -> logging.Logger:
    """把 `name` 這個 logger 設成 `level`，`bridge=True` 時也把 loguru 轉進 `<name>.kit`。

    不設等級的話服務 logger 沿用 root 的 WARNING，`logger.info` 不會送出。
    回傳設好的 logger。
    """
    if not name:
        raise ValueError("logger 名稱不可為空")
    service = logging.getLogger(name)
    service.setLevel(level)
    if bridge:
        bridge_loguru(f"{name}.kit", level=logging.getLevelName(service.level))
    return service


def bridge_loguru(target: str, *, level: str = "INFO") -> None:
    """把 loguru 的 log 轉進標準 logging 的 `target` logger。

    會拿掉整個行程原有的 loguru handler（含預設的 stderr）。loguru 的等級數字與
    logging 相同；SUCCESS 這類 loguru 自訂等級在 logging 顯示成 "Level 25"。
    """

    def sink(message: Message) -> None:
        record = message.record
        exc = record["exception"]
        logging.getLogger(target).log(
            record["level"].no,
            record["message"],
            exc_info=(exc.type, exc.value, exc.traceback) if exc and exc.type else None,  # type: ignore[arg-type]
        )

    loguru_logger.remove()
    loguru_logger.add(sink, level=level, format="{message}")
