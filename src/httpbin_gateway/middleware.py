import re
import time
import uuid
from http import HTTPStatus
from typing import Final

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .context import RequestContext, request_context

REQUEST_ID_HEADER: Final = "X-Request-ID"
_REQUEST_ID_RE: Final = re.compile(r"[A-Za-z0-9._:-]{1,128}")

logger = structlog.get_logger("httpbin_gateway.access")


def accept_request_id(candidate: str | None) -> str:
    """Reuse the caller's id if it is safe to log and forward, otherwise mint a new one."""
    if candidate and _REQUEST_ID_RE.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


class RequestContextMiddleware:
    """Request id, proxy headers and one structured access line per request.

    Pure ASGI: it only observes messages, so a streamed body passes through without an
    extra task or queue, and a streamed response is logged when its body ends.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = accept_request_id(headers.get(REQUEST_ID_HEADER))
        client_host: str | None = scope["client"][0] if scope.get("client") else None
        prior_hops = ", ".join(headers.getlist("x-forwarded-for"))
        forwarded_for = ", ".join(hop for hop in (prior_hops, client_host) if hop) or None
        # The 500 handler runs outside this middleware and reads the id from here.
        scope.setdefault("state", {})["request_id"] = request_id

        status: int | None = None
        bytes_sent = 0
        complete = False
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, bytes_sent, complete
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            elif message["type"] == "http.response.body":
                bytes_sent += len(message.get("body", b""))
                complete = not message.get("more_body", False)
            await send(message)

        token = request_context.set(RequestContext(request_id, forwarded_for))
        event = "request.failed"  # stays so only if the app raised
        try:
            with structlog.contextvars.bound_contextvars(request_id=request_id):
                try:
                    await self.app(scope, receive, send_with_request_id)
                    event = "request.completed" if complete else "request.aborted"
                finally:
                    if event == "request.failed" and status is None:
                        # ServerErrorMiddleware, which wraps this one, answers with a 500.
                        status = HTTPStatus.INTERNAL_SERVER_ERROR
                    went_wrong = (
                        event != "request.completed"
                        or (status or 0) >= HTTPStatus.INTERNAL_SERVER_ERROR
                    )
                    log = logger.warning if went_wrong else logger.info
                    log(
                        event,
                        method=scope["method"],
                        path=scope["path"],
                        status=status,
                        bytes_sent=bytes_sent,
                        duration_ms=round((time.perf_counter() - started) * 1000, 1),
                        client=client_host,
                    )
        finally:
            request_context.reset(token)
