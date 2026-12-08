from collections.abc import AsyncIterator

import anyio
import httpx
import pytest

from tests.harness import Upstream, gateway_app, logged_events, running_gateway, serve

pytestmark = pytest.mark.anyio


class GatedBody(httpx.AsyncByteStream):
    """Upstream body that sends one chunk, then waits for the test before going on."""

    def __init__(self, *, break_after_first: bool = False) -> None:
        self.release = anyio.Event()
        self.closed = anyio.Event()
        self.break_after_first = break_after_first

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"first"
        await self.release.wait()
        if self.break_after_first:
            raise httpx.ReadError("upstream connection reset")
        yield b"-second"

    async def aclose(self) -> None:
        self.closed.set()


def serving(body: GatedBody) -> Upstream:
    async def upstream(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/stream-bytes/12"
        return httpx.Response(
            200, headers={"content-type": "application/octet-stream"}, stream=body
        )

    return upstream


async def test_client_gets_bytes_before_upstream_finishes() -> None:
    body = GatedBody()
    async with (
        running_gateway(serving(body)) as client,
        client.stream("GET", "/stream/12") as response,
    ):
        chunks = response.aiter_raw()
        with anyio.fail_after(2):
            first = await anext(chunks)  # hangs if the gateway buffered the body
        assert not body.closed.is_set()
        body.release.set()
        rest = b"".join([chunk async for chunk in chunks])

    assert first + rest == b"first-second"
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["transfer-encoding"] == "chunked"
    assert body.closed.is_set()


async def test_client_disconnect_closes_upstream(caplog: pytest.LogCaptureFixture) -> None:
    body = GatedBody()  # never released: upstream would stall forever
    async with running_gateway(serving(body)) as client:
        async with client.stream("GET", "/stream/12") as response:
            with anyio.fail_after(2):
                assert await anext(response.aiter_raw()) == b"first"
        # Leaving the block drops the connection in the middle of the body.
        with anyio.fail_after(2):
            await body.closed.wait()

    assert logged_events(caplog, "stream.") == ["stream.client_disconnected"]


async def test_upstream_break_mid_body_truncates_response(caplog: pytest.LogCaptureFixture) -> None:
    body = GatedBody(break_after_first=True)
    async with (
        running_gateway(serving(body)) as client,
        client.stream("GET", "/stream/12") as response,
    ):
        chunks = response.aiter_raw()
        assert await anext(chunks) == b"first"
        body.release.set()
        # No terminating chunk: the client must not mistake a cut body for a complete one.
        with anyio.fail_after(2), pytest.raises(httpx.RemoteProtocolError):
            await anext(chunks)

    assert body.closed.is_set()
    assert logged_events(caplog, "stream.") == ["stream.upstream_failed"]


async def test_stream_cut_by_shutdown_is_logged_as_failed(caplog: pytest.LogCaptureFixture) -> None:
    # Regression: a relay cancelled by uvicorn's shutdown timeout used to be logged as completed.
    body = GatedBody()  # never released
    async with (
        serve(gateway_app(serving(body)), graceful_shutdown=0) as (server, client),
        client.stream("GET", "/stream/12") as response,
    ):
        chunks = response.aiter_raw()
        assert await anext(chunks) == b"first"
        server.should_exit = True  # what SIGTERM does
        with anyio.fail_after(2), pytest.raises(httpx.RemoteProtocolError):
            await anext(chunks)

    assert body.closed.is_set()
    assert logged_events(caplog, "stream.") == ["stream.failed"]
