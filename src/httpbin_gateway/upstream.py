import asyncio
from collections.abc import Mapping
from typing import Final

import httpx
import stamina
import structlog
from pydantic import BaseModel, ValidationError

from .context import request_context
from .errors import (
    UpstreamPayloadError,
    UpstreamPoolExhaustedError,
    UpstreamStatusError,
    UpstreamTimeoutError,
    UpstreamUnavailableError,
)
from .middleware import REQUEST_ID_HEADER

# A query string (httpx parses and re-encodes it, the parameters stay the same) or a mapping.
QueryParams = str | Mapping[str, int]

IDEMPOTENT_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
# An unavailable or overloaded upstream answers with these; repeating a GET is harmless.
RETRYABLE_STATUSES: Final = frozenset({502, 503, 504})


class _RetryableStatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(status_code)
        self.status_code = status_code


def _request_never_sent(exc: BaseException) -> bool:
    """The connection was never established, so the upstream never saw the request.

    Retrying is safe for any method, POST included.
    """
    return isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)


def _retryable_for_idempotent(exc: BaseException) -> bool:
    """Transient failures where repeating a side-effect-free request is harmless."""
    return _request_never_sent(exc) or isinstance(
        exc,
        _RetryableStatusError
        | httpx.ReadTimeout
        | httpx.WriteTimeout
        | httpx.ReadError
        | httpx.WriteError
        | httpx.RemoteProtocolError,
    )


async def stamp_proxy_headers(request: httpx.Request) -> None:
    """httpx request hook: carry the request id and the client chain to the upstream."""
    context = request_context.get()
    if context is None:
        return
    request.headers[REQUEST_ID_HEADER] = context.request_id
    if context.forwarded_for:
        request.headers["X-Forwarded-For"] = context.forwarded_for


class UpstreamClient:
    """The only place that talks to httpbin.

    It owns timeouts, the retry policy and the mapping of every failure to a
    ``GatewayError``, so endpoints never see a raw httpx exception.
    """

    def __init__(self, client: httpx.AsyncClient, *, deadline: float, max_attempts: int) -> None:
        self._client = client
        self._deadline = deadline
        self._max_attempts = max_attempts

    async def get_json[M: BaseModel](self, path: str, *, params: QueryParams, model: type[M]) -> M:
        response = await self._send(
            "GET", path, params=params, headers={"Accept": "application/json"}
        )
        return _parse(response, model)

    async def post_form[M: BaseModel](
        self, path: str, *, form: Mapping[str, str], model: type[M]
    ) -> M:
        response = await self._send("POST", path, data=form, headers={"Accept": "application/json"})
        return _parse(response, model)

    async def get_html(self, path: str) -> str:
        response = await self._send("GET", path, headers={"Accept": "text/html"})
        if response.headers.get("content-type", "").split(";")[0].strip() != "text/html":
            raise UpstreamPayloadError("Upstream did not return HTML.")
        return response.text

    async def open_stream(self, path: str, *, params: QueryParams) -> httpx.Response:
        """Return a response whose headers have arrived and whose body is still unread.

        The caller owns it and must ``aclose()`` it.
        """
        # identity: relay the bytes as they are instead of a coding the client never asked for.
        headers = {"Accept-Encoding": "identity"}
        return await self._send("GET", path, params=params, headers=headers, stream=True)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        stream: bool = False,
        params: QueryParams | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        idempotent = method in IDEMPOTENT_METHODS
        retry_on = _retryable_for_idempotent if idempotent else _request_never_sent
        try:
            with structlog.contextvars.bound_contextvars(upstream=f"{method} {path}"):
                async with asyncio.timeout(self._deadline):
                    async for attempt in stamina.retry_context(
                        on=retry_on,
                        attempts=self._max_attempts,
                        timeout=self._deadline,
                        wait_initial=0.05,
                        wait_max=1.0,
                        wait_jitter=0.1,
                    ):
                        with attempt:
                            request = self._client.build_request(
                                method, path, params=params, data=data, headers=headers
                            )
                            response = await self._client.send(request, stream=stream)
                            await _ensure_success(response)
                            return response
        except _RetryableStatusError as exc:
            raise UpstreamStatusError(
                f"Upstream responded with HTTP {exc.status_code}.", upstream_status=exc.status_code
            ) from exc
        except httpx.PoolTimeout as exc:
            raise UpstreamPoolExhaustedError("All upstream connections are busy.") from exc
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise UpstreamTimeoutError("Upstream did not respond in time.") from exc
        except httpx.DecodingError as exc:
            raise UpstreamPayloadError("Upstream sent a body that could not be decoded.") from exc
        except httpx.HTTPError as exc:
            raise UpstreamUnavailableError("Upstream connection failed.") from exc
        raise AssertionError("unreachable: retry_context either returns or raises")


async def _ensure_success(response: httpx.Response) -> None:
    if response.is_success:
        return
    await response.aclose()
    if response.status_code in RETRYABLE_STATUSES:
        raise _RetryableStatusError(response.status_code)
    raise UpstreamStatusError(
        f"Upstream responded with HTTP {response.status_code}.",
        upstream_status=response.status_code,
    )


def _parse[M: BaseModel](response: httpx.Response, model: type[M]) -> M:
    try:
        return model.model_validate_json(response.content)
    except ValidationError as exc:
        raise UpstreamPayloadError("Upstream returned an unexpected payload.") from exc
