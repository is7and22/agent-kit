"""讀檔服務的 client：`HttpReader` 實作 `DocumentReader`，項目端用它，不必裝 Docling。"""

from __future__ import annotations

import httpx

from dev.ingest.model import ParsedDocument
from dev.ingest.reader import ReadError


class ReadServiceError(Exception):
    """讀檔服務本身出問題（連不上、5xx、回應格式不對）。和 `ReadError`（檔案的問題）分開，呼叫端才知道要不要重試。"""


class HttpReader:
    def __init__(self, base_url: str, *, timeout_s: float = 330.0, client: httpx.AsyncClient | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s
        self._client = client
        self.name = f"http:{self._base}"

    async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
        files = {"file": (source_id, data, mime)}
        form = {"source_id": source_id, "mime": mime}
        try:
            if self._client is not None:
                resp = await self._client.post(f"{self._base}/read", files=files, data=form, timeout=self._timeout)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.post(f"{self._base}/read", files=files, data=form)
        except httpx.HTTPError as e:
            raise ReadServiceError(f"讀檔服務呼叫失敗：{e!r}") from e
        if resp.status_code in (413, 422):
            raise ReadError(_error(resp))
        if resp.status_code != 200:
            raise ReadServiceError(f"讀檔服務回 {resp.status_code}：{_error(resp)}")
        try:
            body = resp.json()
            if not isinstance(body, dict):
                raise TypeError(f"回應要是 JSON 物件，拿到 {type(body).__name__}")
            return ParsedDocument.from_dict(body)
        except (ValueError, KeyError, TypeError) as e:
            raise ReadServiceError(f"讀檔服務回應格式不對：{e}") from e


def _error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    return str(body.get("error", body)) if isinstance(body, dict) else str(body)
