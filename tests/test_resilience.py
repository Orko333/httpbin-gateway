import anyio
import httpx
import pytest

from tests.harness import Upstream, closed_port_url, httpbin_like, running_gateway

pytestmark = pytest.mark.anyio


# A buffered call and a stream go through different code paths.
@pytest.mark.parametrize("path", ["/get", "/stream/16"])
async def test_unreachable_upstream_is_a_502_problem(path: str) -> None:
    async with running_gateway(closed_port_url()) as client:
        response = await client.get(path)

    assert response.status_code == 502
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem["code"] == "upstream_unavailable"
    assert problem["request_id"] == response.headers["x-request-id"]


async def read_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("no answer", request=request)


async def hangs(request: httpx.Request) -> httpx.Response:
    await anyio.sleep(30)
    raise AssertionError("the deadline should have cancelled this")


async def server_error(request: httpx.Request) -> httpx.Response:
    return httpx.Response(500)


async def not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>")


@pytest.mark.parametrize(
    ("upstream", "status", "code"),
    [
        (read_timeout, 504, "upstream_timeout"),
        (hangs, 504, "upstream_timeout"),
        (server_error, 502, "upstream_error_status"),
        (not_json, 502, "upstream_invalid_payload"),
    ],
)
async def test_upstream_failures_never_become_500(
    upstream: Upstream, status: int, code: str
) -> None:
    async with running_gateway(upstream, upstream_deadline=0.5) as client:
        response = await client.get("/get")

    assert response.status_code == status
    assert response.json()["code"] == code


@pytest.mark.parametrize(
    ("method", "path", "first_failure", "calls", "status"),
    [
        ("GET", "/get", 503, 2, 200),  # idempotent: retried
        ("GET", "/stream/4", 503, 2, 200),  # retried before the first byte is relayed
        ("POST", "/post", 503, 1, 502),  # upstream may already have acted on it
        ("POST", "/post", "refused", 2, 200),  # never reached upstream: safe to repeat
    ],
)
async def test_retries_only_where_repeating_is_safe(
    method: str, path: str, first_failure: int | str, calls: int, status: int
) -> None:
    attempts = 0

    async def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            return await httpbin_like(request)
        if first_failure == "refused":
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(int(first_failure))

    async with running_gateway(flaky) as client:
        response = await client.request(method, path, json={"a": 1} if method == "POST" else None)

    assert (response.status_code, attempts) == (status, calls)
