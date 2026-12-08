from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Per-request data that every upstream call has to carry."""

    request_id: str
    forwarded_for: str | None


request_context: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)
