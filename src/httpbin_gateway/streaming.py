import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Final, cast

import anyio
import httpx
import structlog
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

# Headers that describe the bytes themselves. The body is relayed raw, so they stay valid.
_PASSTHROUGH_HEADERS: Final = ("content-type", "content-length", "content-encoding")

logger = structlog.get_logger("httpbin_gateway.streaming")


class UpstreamStreamingResponse(StreamingResponse):
    """Relay an upstream body chunk by chunk and always release the upstream connection.

    When the client disconnects, Starlette cancels the relay (uvicorn speaks ASGI 2.3) or
    raises ``ClientDisconnect`` (ASGI 2.4 servers), and reading from upstream stops. When
    upstream breaks mid-body the status line is already out, so the connection is dropped
    without the final chunk and the client gets a read error.

    Cleanup sits in ``finally`` under a shielded cancel scope: a ``BackgroundTask`` is
    skipped when the body iterator raises or the request task is cancelled.
    """

    media_type = "application/octet-stream"  # used only if upstream sent no Content-Type

    def __init__(self, upstream: httpx.Response) -> None:
        self._upstream = upstream
        self._bytes_sent = 0
        self._exhausted = False
        self._relay_iterator = self._relay()
        headers = {
            name: upstream.headers[name]
            for name in _PASSTHROUGH_HEADERS
            if name in upstream.headers
        }
        super().__init__(self._relay_iterator, status_code=upstream.status_code, headers=headers)

    async def _relay(self) -> AsyncGenerator[bytes, None]:
        # aiter_raw() is an async generator typed as AsyncIterator; aclosing() closes it
        # together with the relay.
        raw = cast(AsyncGenerator[bytes, None], self._upstream.aiter_raw())
        async with aclosing(raw) as chunks:
            async for chunk in chunks:
                self._bytes_sent += len(chunk)
                yield chunk
        self._exhausted = True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = time.perf_counter()
        outcome = "failed"  # kept for cancellation and unexpected errors, which propagate
        error: Exception | None = None
        try:
            await super().__call__(scope, receive, send)
            outcome = "completed" if self._exhausted else "client_disconnected"
        except ClientDisconnect:
            outcome = "client_disconnected"
        except httpx.HTTPError as exc:
            # Not re-raised: returning before the final body message makes the server
            # close the connection, and that is how the client learns the body was cut.
            outcome, error = "upstream_failed", exc
        finally:
            with anyio.CancelScope(shield=True):
                await self._relay_iterator.aclose()
                await self._upstream.aclose()
            quiet = outcome in {"completed", "client_disconnected"}
            (logger.info if quiet else logger.warning)(
                f"stream.{outcome}",
                bytes_sent=self._bytes_sent,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                error=repr(error) if error else None,
            )
