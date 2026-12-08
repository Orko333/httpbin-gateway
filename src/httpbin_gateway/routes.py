from typing import Annotated, Any, Final

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import JsonValue

from .errors import PROBLEM_MEDIA_TYPE
from .schemas import GetResponse, Health, HttpbinGet, PostResponse, Problem
from .streaming import UpstreamStreamingResponse
from .transform import mark_word, to_form_fields
from .upstream import UpstreamClient


async def get_upstream(request: Request) -> UpstreamClient:
    upstream: UpstreamClient = request.app.state.upstream
    return upstream


async def require_json_body(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/json" and not (
        media_type.startswith("application/") and media_type.endswith("+json")
    ):
        raise HTTPException(415, "Send the body as JSON with Content-Type: application/json.")


Upstream = Annotated[UpstreamClient, Depends(get_upstream)]


def _problem(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {PROBLEM_MEDIA_TYPE: {"schema": Problem.model_json_schema()}},
    }


UPSTREAM_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    502: _problem("Upstream unreachable, failed, or returned something unexpected"),
    503: _problem("No free upstream connection in the pool"),
    504: _problem("Upstream did not answer in time"),
}

BINARY_SCHEMA: Final = {"type": "string", "format": "binary"}

router = APIRouter()


@router.get("/get", responses=UPSTREAM_ERRORS)
async def proxy_get(request: Request, upstream: Upstream) -> GetResponse:
    """Forward the query string to httpbin `/get` and add `"patched": true` to its answer."""
    answer = await upstream.get_json("/get", params=request.url.query, model=HttpbinGet)
    return GetResponse.from_upstream(answer)


@router.post(
    "/post",
    dependencies=[Depends(require_json_body)],
    responses={**UPSTREAM_ERRORS, 415: _problem("Body is not JSON")},
)
async def proxy_post(
    payload: Annotated[
        dict[str, JsonValue],
        Body(examples=[{"name": "Ada", "age": 36, "tags": ["math", "code"]}]),
    ],
    upstream: Upstream,
) -> PostResponse:
    """Send a JSON object to httpbin `/post` as form fields and return `form` and `origin`.

    httpbin only fills `form` for form-encoded bodies, so top-level string values go as
    they are and every other value goes as compact JSON.
    """
    try:
        form = to_form_fields(payload)
    except ValueError as exc:  # NaN or Infinity: Python's json accepts them, JSON does not
        raise HTTPException(422, "Numbers must be finite.") from exc
    return await upstream.post_form("/post", form=form, model=PostResponse)


@router.get(
    "/html",
    response_class=HTMLResponse,
    responses={200: {"content": {"text/html": {}}}, **UPSTREAM_ERRORS},
)
async def proxy_html(upstream: Upstream) -> HTMLResponse:
    """Fetch httpbin `/html` and wrap every standalone word `so` as `#so#`."""
    return HTMLResponse(mark_word(await upstream.get_html("/html"), "so"))


@router.get(
    "/stream/{n}",
    # FastAPI looks for a default status in the response class signature, and this class
    # has none: it takes the status from upstream.
    status_code=200,
    response_class=UpstreamStreamingResponse,
    responses={
        200: {"content": {"application/octet-stream": {"schema": BINARY_SCHEMA}}},
        **UPSTREAM_ERRORS,
    },
)
async def proxy_stream(
    n: Annotated[int, Path(ge=0, description="Number of random bytes")],
    upstream: Upstream,
    seed: Annotated[int | None, Query(description="Makes the bytes reproducible")] = None,
    chunk_size: Annotated[int | None, Query(ge=1, description="Upstream chunk size")] = None,
) -> UpstreamStreamingResponse:
    """Relay httpbin `/stream-bytes/{n}` chunk by chunk, without buffering the body."""
    options = {"seed": seed, "chunk_size": chunk_size}
    params = {name: value for name, value in options.items() if value is not None}
    upstream_response = await upstream.open_stream(f"/stream-bytes/{n}", params=params)
    return UpstreamStreamingResponse(upstream_response)


@router.get("/healthz", tags=["ops"])
async def healthz() -> Health:
    """Liveness probe. It never calls upstream: an httpbin outage must not restart the gateway."""
    return Health()
