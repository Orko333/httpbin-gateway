import re
from urllib.parse import parse_qsl

import httpx
import pytest

from tests.harness import httpbin_like, running_gateway

pytestmark = pytest.mark.anyio


async def test_get_forwards_query_and_adds_patched() -> None:
    seen: list[httpx.Request] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "args": {"foo": ["bar", "baz"], "x": "1"},
                "headers": {"Host": "upstream.test"},
                "origin": "10.0.0.1",
                "url": str(request.url),
                "method": "GET",
            },
        )

    async with running_gateway(upstream) as client:
        response = await client.get("/get?foo=bar&foo=baz&x=1")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert seen[0].url.path == "/get"
    assert seen[0].url.params.multi_items() == [("foo", "bar"), ("foo", "baz"), ("x", "1")]
    assert response.json() == {
        "args": {"foo": ["bar", "baz"], "x": "1"},
        "headers": {"Host": "upstream.test"},
        "origin": "10.0.0.1",
        "url": "http://upstream.test/get?foo=bar&foo=baz&x=1",
        "method": "GET",  # a field the gateway does not know about is kept
        "patched": True,
    }


async def test_post_sends_json_as_form_and_returns_form_and_origin() -> None:
    async def upstream(request: httpx.Request) -> httpx.Response:
        assert request.headers["content-type"] == "application/x-www-form-urlencoded"
        form = dict(parse_qsl(request.content.decode()))
        return httpx.Response(200, json={"form": form, "origin": "10.0.0.1", "json": None})

    payload = {"name": "Ada", "age": 36, "admin": False, "tags": ["math"], "meta": {"x": None}}
    async with running_gateway(upstream) as client:
        response = await client.post("/post", json=payload)

    assert response.status_code == 200
    assert response.json() == {
        "form": {
            "name": "Ada",
            "age": "36",
            "admin": "false",
            "tags": '["math"]',
            "meta": '{"x":null}',
        },
        "origin": "10.0.0.1",
    }


@pytest.mark.parametrize(
    ("body", "content_type", "status"),
    [
        (b"[1, 2]", "application/json", 422),
        (b'{"a": 1e400}', "application/json", 422),  # Infinity has no JSON form
        (b'{"a": 1}', "text/plain", 415),
        (b'{"a": "' + b"x" * 64 + b'"}', "application/json", 413),
    ],
)
async def test_post_rejects_bodies_it_cannot_forward(
    body: bytes, content_type: str, status: int
) -> None:
    async def upstream(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be called")

    async with running_gateway(upstream, max_request_body=64) as client:
        response = await client.post("/post", content=body, headers={"content-type": content_type})

    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"


async def test_html_wraps_only_the_standalone_word_so() -> None:
    page = (
        "<html><head><style>.so {}</style><script>var so = 1;</script></head>"
        '<body class="so"><!-- so --><p>So so, also soul. (so) so-called so</p></body></html>'
    )

    async def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html=page)

    async with running_gateway(upstream) as client:
        response = await client.get("/html")

    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.text == page.replace(
        "<p>So so, also soul. (so) so-called so</p>",
        "<p>So #so#, also soul. (#so#) #so#-called #so#</p>",
    )


@pytest.mark.parametrize(
    ("sent", "kept"), [("trace-42", True), ("not valid!", False), (None, False)]
)
async def test_request_id_and_client_chain_reach_upstream(sent: str | None, kept: bool) -> None:
    seen: list[httpx.Request] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return await httpbin_like(request)

    # Two X-Forwarded-For lines are one list (RFC 9110); the gateway appends the peer.
    headers = [("X-Forwarded-For", "203.0.113.7"), ("X-Forwarded-For", "198.51.100.2")]
    headers += [("X-Request-ID", sent)] if sent else []
    async with running_gateway(upstream) as client:
        response = await client.get("/get", headers=headers)

    request_id = response.headers["x-request-id"]
    assert request_id == sent if kept else re.fullmatch(r"[0-9a-f]{32}", request_id)
    assert seen[0].headers["x-request-id"] == request_id
    assert seen[0].headers["x-forwarded-for"] == "203.0.113.7, 198.51.100.2, 127.0.0.1"


async def test_openapi_schema_documents_every_endpoint() -> None:
    # Regression: /openapi.json used to fail with 500 on the streaming route.
    async with running_gateway(httpbin_like) as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert {"/get", "/post", "/html", "/stream/{n}"} <= paths.keys()
    assert "application/octet-stream" in paths["/stream/{n}"]["get"]["responses"]["200"]["content"]
