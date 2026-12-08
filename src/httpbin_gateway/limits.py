from fastapi import HTTPException, Request
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import problem_response


class BodySizeLimitMiddleware:
    """Answer 413 as problem+json, whether the size is declared or only seen while reading.

    FastAPI's built-in ``max_body_size`` replaces every response with a plain-text 413 when
    Content-Length is too large. That breaks the error contract and drops the request id.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        detail = f"Request body is larger than {self.max_bytes} bytes."
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_bytes:
            # Refuse before reading a single byte.
            await problem_response(Request(scope), 413, detail=detail)(scope, receive, send)
            return

        received = 0

        async def receive_within_limit() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # Chunked body without Content-Length: stop as soon as it overflows.
                    raise HTTPException(413, detail)
            return message

        await self.app(scope, receive_within_limit, send)
