"""使用者訊息的附檔：從 AG-UI 的 content 陣列拆出來，交給這一輪的節點。

AG-UI 的使用者訊息 `content` 可以是字串，也可以是一串內容（`text`、`document` …）。提問只取文字；
`document` 收成 `Attachment`，節點要用時自己取：

    from dev.chat.attachments import current_attachments

    async def read_file(state):
        for a in current_attachments():
            if a.kind == "data":
                text = await parse(base64.b64decode(a.value), a.mime_type)

## 規則

- 三個入口（串流與同步的 `build_copilot_router`、`run_mcp_turn`、直接呼叫 `run_turn`）都經
  `TurnInput.attachments`，節點用同一個函式取；沒有附檔是空 tuple
- 附檔不進提問、不進紀錄的 `question`、不進 graph state（所以也不進 checkpoint），也不會自動送進模型
- 只屬於帶它來的那一輪。續答與客戶端工具結果回來的那一輪是另一個請求，拿到的是空的：`interrupt()`
  之後還要用的東西，在中斷前存進 state（存解析結果或自己的檔案編號，不要存 base64）
- 內容、檔名、mimeType、url 都是客戶端給的，不可信。kit 不解碼、不下載；`url` 要抓之前由 agent 檢查
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

from loguru import logger

AttachmentKind = Literal["data", "url", "file"]


@dataclass(frozen=True)
class Attachment:
    """一個附檔，照客戶端給的原樣。

    `kind` 決定 `value` 是什麼：`data` 是 base64 字串、`url` 是網址、`file` 是模型供應商發的檔案代號
    （`provider` 是哪一家，可能沒給）。`value` 不進 repr，log 到整個物件時不會帶出內容。
    """

    kind: AttachmentKind
    value: str = field(repr=False)
    mime_type: str | None = None
    filename: str | None = None
    provider: str | None = None


def split_user_content(content: Sequence[object]) -> tuple[str, tuple[Attachment, ...]]:
    """AG-UI 的 content 陣列 → （提問文字，附檔）。文字部分依序直接接起來，不加分隔。

    圖片、聲音、影片等其他種類不支援：有別的內容可處理時略過並記 warning（只記種類）。格式不對，或
    整則都是不支援的種類，丟 `ValueError`（訊息不帶內容）：略過的話會變成一則空訊息，使用者以為送到了。
    """
    texts: list[str] = []
    attachments: list[Attachment] = []
    unsupported: list[str] = []
    for i, part in enumerate(content, start=1):
        where = f"content 第 {i} 項"
        if not isinstance(part, Mapping):
            raise ValueError(f"{where}要是物件")
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str):
                raise ValueError(f"{where}是 text，缺字串的 text")
            texts.append(text)
        elif kind == "document":
            attachments.append(_document(part, where))
        else:
            unsupported.append(str(kind)[:40])
    if unsupported:
        if not texts and not attachments:
            raise ValueError("content 沒有可處理的內容，只支援 text 與 document")
        logger.warning("[attachments] 略過不支援的內容種類 | types={}", unsupported)
    return "".join(texts), tuple(attachments)


def _document(part: Mapping[str, object], where: str) -> Attachment:
    source = part.get("source")
    if not isinstance(source, Mapping):
        raise ValueError(f"{where}是 document，缺 source")
    value = source.get("value")
    if not isinstance(value, str) or not value:
        raise ValueError(f"{where}的 source 缺 value（要是非空字串）")
    kind = source.get("type")
    mime_type = _text(source.get("mimeType"))
    # 協定沒有檔名欄位：客戶端放在開放的 `metadata.filename`，也有直接放在這一項上的
    metadata = part.get("metadata")
    filename = _text(metadata.get("filename")) if isinstance(metadata, Mapping) else None
    filename = filename or _text(part.get("filename"))
    if kind == "data":
        if mime_type is None:
            raise ValueError(f"{where}的 source 是 data，缺 mimeType")
        return Attachment("data", value, mime_type, filename)
    if kind == "url":
        return Attachment("url", value, mime_type, filename)
    if kind == "file":
        return Attachment("file", value, mime_type, filename, _text(source.get("provider")))
    raise ValueError(f"{where}的 source.type 只能是 data、url、file")


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


_CURRENT: ContextVar[tuple[Attachment, ...]] = ContextVar("dev_chat_attachments", default=())


def current_attachments() -> tuple[Attachment, ...]:
    """這一輪使用者訊息帶的附檔，照訊息裡的順序；沒有就是空的。在節點裡呼叫。"""
    return _CURRENT.get()


@contextmanager
def provide_attachments(attachments: Sequence[Attachment]) -> Iterator[None]:
    """這一輪的附檔。核心用；項目不必直接呼叫（單獨測節點時可以用它給附檔）。"""
    token = _CURRENT.set(tuple(attachments))
    try:
        yield
    finally:
        try:
            _CURRENT.reset(token)
        except ValueError:  # 跨 context 收尾（async generator 被別的 task 關掉）時 reset 不了
            _CURRENT.set(())


__all__ = ["Attachment", "AttachmentKind", "current_attachments", "provide_attachments", "split_user_content"]
