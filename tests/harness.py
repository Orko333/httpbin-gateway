import asyncio
import socket
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager

import anyio
import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from httpbin_gateway.config import Settings
from httpbin_gateway.main import create_app

Upstream = Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]


def gateway_app(upstream: Upstream | str, **settings: float) -> FastAPI:
    """The gateway in front of a mock handler or a real base URL."""
    url = upstream if isinstance(upstream, str) else "http://upstream.test"
    mock = None if isinstance(upstream, str) else httpx.MockTransport(upstream)
    # model_validate skips environment variables, so a developer's shell can't leak in.
    return create_app(Settings.model_validate({"upstream_url": url, **settings}), transport=mock)


@asynccontextmanager
async def running_gateway(
    upstream: Upstream | str, **settings: float
) -> AsyncIterator[httpx.AsyncClient]:
    """Serve the gateway with uvicorn on a real socket and return a client for it."""
    async with serve(gateway_app(upstream, **settings)) as (_, client):
        yield client


@asynccontextmanager
async def serve(
    app: FastAPI, *, graceful_shutdown: int | None = None
) -> AsyncIterator[tuple[uvicorn.Server, httpx.AsyncClient]]:
    """Run ``app`` on uvicorn at a free port.

    A real server because httpx's ASGITransport buffers whole responses, which would hide
    exactly what the streaming tests check.
    """
    config = uvicorn.Config(
        app,
        port=0,
        proxy_headers=False,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=graceful_shutdown,
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    with anyio.fail_after(5):
        while not server.started:  # uvicorn exposes no startup event to await
            if serving.done():
                serving.result()  # surfaces the startup error
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            yield server, client
    finally:
        server.should_exit = True
        await serving


def closed_port_url() -> str:
    """URL of a local port nothing listens on: connecting is refused at once."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


async def httpbin_like(request: httpx.Request) -> httpx.Response:
    """A minimal valid httpbin answer for each upstream path the gateway calls."""
    if request.url.path == "/html":
        return httpx.Response(200, html="<p>so</p>")
    if request.url.path.startswith("/stream-bytes/"):
        size = int(request.url.path.rsplit("/", 1)[1])
        # httpx reads a content= body in advance; a stream= body is read like a network one.
        return httpx.Response(200, stream=httpx.ByteStream(bytes(size)))
    return httpx.Response(
        200,
        json={"args": {}, "headers": {}, "origin": "10.0.0.1", "url": str(request.url), "form": {}},
    )


def logged_events(caplog: pytest.LogCaptureFixture, prefix: str) -> list[str]:
    return [
        str(record.msg["event"])
        for record in caplog.records
        if isinstance(record.msg, dict) and str(record.msg.get("event", "")).startswith(prefix)
    ]
