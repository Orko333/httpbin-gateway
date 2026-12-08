from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

# httpbin returns a single value as a string and a repeated one as a list.
FieldValue = str | list[str]


class HttpbinGet(BaseModel):
    """Body of httpbin ``GET /get``; unknown fields are kept as they are."""

    model_config = ConfigDict(extra="allow")

    args: dict[str, FieldValue]
    headers: dict[str, FieldValue]
    origin: str
    url: str


class GetResponse(HttpbinGet):
    patched: Literal[True] = True

    @classmethod
    def from_upstream(cls, upstream: HttpbinGet) -> Self:
        return cls.model_validate({**upstream.model_dump(), "patched": True})


class PostResponse(BaseModel):
    form: dict[str, FieldValue] = Field(
        description="Form fields exactly as httpbin received them, i.e. what the gateway sent."
    )
    origin: str


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Problem(BaseModel):
    """RFC 9457 problem details; ``code`` and ``request_id`` are extension members."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    code: str
    request_id: str | None = None
    upstream_status: int | None = None
    errors: list[dict[str, Any]] | None = None
