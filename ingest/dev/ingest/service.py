"""讀檔服務：把一個 `DocumentReader` 包成無狀態的 HTTP 服務。選用安裝 `dev-ingest[service]`。

    app = create_app(DoclingReader(artifacts_path="/models/docling"), DEFAULT_POST)
    # uvicorn 或任何 ASGI server 跑 app

- `POST /read`：multipart，欄位 `file`（必填）、`source_id`（選填，預設檔名）、`mime`（選填，預設上傳的
  content type）。回 `ParsedDocument` 的 JSON（`ParsedDocument.to_dict()`）
- `GET /health`：回 `{"status": "ok", "reader": 實作名}`

| 狀況 | 回應 |
|---|---|
| 讀成功 | 200，`ParsedDocument` JSON |
| 壞檔、格式不支援、缺 `file`、multipart 壞掉 | 422，`{"error": 原因}` |
| 超過大小上限 | 413，`{"error": 原因}` |
| 超過逾時 | 504，`{"error": 原因}` |

逾時只是不再等：Docling 在執行緒裡跑，逾時後那次轉換仍會跑完才釋放。要真的限制資源，
在部署層限制同時請求數與記憶體。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dev.ingest.postprocess import PostProcessor, run_all
from dev.ingest.reader import DocumentReader, ReadError

logger = logging.getLogger(__name__)


def create_app(
    reader: DocumentReader,
    post: Sequence[PostProcessor] = (),
    *,
    max_bytes: int = 50 * 1024 * 1024,
    timeout_s: float = 300.0,
) -> Starlette:
    reader_name = str(getattr(reader, "name", type(reader).__name__))  # name 不在 Protocol 裡，沒有就用類別名

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "reader": reader_name})

    async def read(request: Request) -> JSONResponse:
        length = request.headers.get("content-length") or "0"
        if not length.isdigit():
            return JSONResponse({"error": "content-length 不是數字"}, status_code=422)
        if int(length) > max_bytes + 64 * 1024:
            return JSONResponse({"error": f"檔案超過上限 {max_bytes} bytes"}, status_code=413)
        try:
            form = await request.form(max_part_size=max_bytes + 1)
        except MultiPartException as e:
            return JSONResponse({"error": f"multipart 格式不對：{e.message}"}, status_code=422)
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            return JSONResponse({"error": "缺 multipart 欄位 file"}, status_code=422)
        data = await upload.read()
        if len(data) > max_bytes:
            return JSONResponse({"error": f"檔案超過上限 {max_bytes} bytes"}, status_code=413)
        source_id = str(form.get("source_id") or upload.filename or "upload")
        mime = str(form.get("mime") or upload.content_type or "application/octet-stream")
        try:
            doc = await asyncio.wait_for(reader.read(data, mime, source_id), timeout=timeout_s)
        except ReadError as e:
            return JSONResponse({"error": e.reason}, status_code=422)
        except TimeoutError:
            logger.warning("[ingest] 讀 %s 超過 %s 秒", source_id, timeout_s)
            return JSONResponse({"error": f"讀檔超過 {timeout_s} 秒"}, status_code=504)
        return JSONResponse(run_all(doc, post).to_dict())

    return Starlette(routes=[Route("/health", health), Route("/read", read, methods=["POST"])])
