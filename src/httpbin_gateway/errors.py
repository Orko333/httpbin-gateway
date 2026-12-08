from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, ClassVar, Final

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .middleware import REQUEST_ID_HEADER
from .schemas import Problem

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"

logger = structlog.get_logger("httpbin_gateway.errors")


class GatewayError(Exception):
    """An upstream failure the gateway answers with a 5xx of its own, never a bare 500."""

    status_code: ClassVar[int] = HTTPStatus.BAD_GATEWAY
    code: ClassVar[str] = "bad_gateway"

    def __init__(self, detail: str, *, upstream_status: int | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.upstream_status = upstream_status


class UpstreamUnavailableError(GatewayError):
    code = "upstream_unavailable"


class UpstreamTimeoutError(GatewayError):
    status_code = HTTPStatus.GATEWAY_TIMEOUT
    code = "upstream_timeout"


class UpstreamStatusError(GatewayError):
    code = "upstream_error_status"


class UpstreamPayloadError(GatewayError):
    code = "upstream_invalid_payload"


class UpstreamPoolExhaustedError(GatewayError):
    status_code = HTTPStatus.SERVICE_UNAVAILABLE
    code = "upstream_pool_exhausted"


def problem_response(
    request: Request,
    status: int,
    code: str | None = None,
    detail: str | None = None,
    *,
    upstream_status: int | None = None,
    errors: list[dict[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    request_id: str | None = request.scope.get("state", {}).get("request_id")
    title = HTTPStatus(status).phrase
    problem = Problem(
        title=title,
        status=status,
        detail=detail,
        code=code or title.lower().replace(" ", "_").replace("-", "_"),
        request_id=request_id,
        upstream_status=upstream_status,
        errors=errors,
    )
    response_headers = dict(headers or {})
    if request_id:
        # Responses built outside RequestContextMiddleware (the 500 handler) need it too.
        response_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers=response_headers,
        media_type=PROBLEM_MEDIA_TYPE,
    )


async def _gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
    logger.warning(
        "upstream.failed",
        code=exc.code,
        detail=exc.detail,
        upstream_status=exc.upstream_status,
        cause=repr(exc.__cause__) if exc.__cause__ else None,
    )
    return problem_response(
        request, exc.status_code, exc.code, exc.detail, upstream_status=exc.upstream_status
    )


async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    phrase = HTTPStatus(exc.status_code).phrase
    detail = exc.detail if exc.detail != phrase else None
    return problem_response(request, exc.status_code, detail=detail, headers=exc.headers)


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return problem_response(
        request,
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "validation_error",
        "Request validation failed.",
        errors=errors,
    )


async def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    # uvicorn logs the traceback itself (Starlette re-raises after this handler).
    return problem_response(request, HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error")


def install_error_handlers(app: FastAPI) -> None:
    """Render every error as application/problem+json with the request id."""
    app.exception_handler(GatewayError)(_gateway_error)
    app.exception_handler(StarletteHTTPException)(_http_error)
    app.exception_handler(RequestValidationError)(_validation_error)
    app.exception_handler(Exception)(_unhandled_error)
