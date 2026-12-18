from __future__ import annotations

import asyncio

import httpx
import pytest
from ingest_fakes import FakeReader

from starlette.applications import Starlette

from dev.ingest import DEFAULT_POST, HttpReader, ParsedDocument, ReadError, ReadServiceError
from dev.ingest.service import create_app

BASE = "http://reader.test"


def _reader(app: Starlette) -> HttpReader:
    return HttpReader(BASE, client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))


async def test_http_reader_returns_same_document_as_direct_call() -> None:
    reader = FakeReader()
    data = "第一段。\n第二段 Python 3.11。".encode()
    direct = await reader.read(data, "text/plain", "a.txt")
    via_http = await _reader(create_app(reader)).read(data, "text/plain", "a.txt")
    assert via_http == direct


async def test_post_processors_run_in_service() -> None:
    data = "讓使用者 有共同遵循".encode()
    doc = await _reader(create_app(FakeReader(), DEFAULT_POST)).read(data, "text/plain", "a.txt")
    assert doc.blocks[0].text == "讓使用者有共同遵循"


async def test_broken_file_is_422_with_reason_and_read_error_on_client() -> None:
    app = create_app(FakeReader())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        resp = await client.post("/read", files={"file": ("x.pdf", b"BROKEN", "application/pdf")})
    assert resp.status_code == 422
    assert resp.json() == {"error": "假讀檔器：壞檔"}
    with pytest.raises(ReadError, match="壞檔"):
        await _reader(app).read(b"BROKEN", "application/pdf", "x.pdf")


async def test_missing_file_field_is_422() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(FakeReader())), base_url=BASE) as client:
        resp = await client.post("/read", data={"source_id": "x"})
    assert resp.status_code == 422


async def test_broken_multipart_is_422() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(FakeReader())), base_url=BASE) as client:
        resp = await client.post(
            "/read", content=b"--x\r\nbroken", headers={"content-type": "multipart/form-data; boundary=x"}
        )
    assert resp.status_code == 422


async def test_non_object_json_is_service_error() -> None:
    def array(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2])

    reader = HttpReader(BASE, client=httpx.AsyncClient(transport=httpx.MockTransport(array)))
    with pytest.raises(ReadServiceError, match="JSON 物件"):
        await reader.read(b"a", "text/plain", "a.txt")


async def test_oversized_file_is_413() -> None:
    app = create_app(FakeReader(), max_bytes=10)
    with pytest.raises(ReadError, match="上限"):
        await _reader(app).read(b"x" * 100, "text/plain", "big.txt")


async def test_timeout_is_504_and_service_error_on_client() -> None:
    class Slow(FakeReader):
        async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
            await asyncio.Event().wait()
            raise AssertionError("不會到這裡")

    with pytest.raises(ReadServiceError, match="504"):
        await _reader(create_app(Slow(), timeout_s=0.01)).read(b"a", "text/plain", "a.txt")


async def test_health() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(FakeReader())), base_url=BASE) as client:
        resp = await client.get("/health")
    assert resp.json() == {"status": "ok", "reader": "fake/1"}


async def test_unreachable_service_is_service_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    reader = HttpReader(BASE, client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    with pytest.raises(ReadServiceError):
        await reader.read(b"a", "text/plain", "a.txt")
