from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import structlog
from fastapi import FastAPI

from . import __version__
from .config import Settings
from .errors import install_error_handlers
from .limits import BodySizeLimitMiddleware
from .logs import configure_logging
from .middleware import RequestContextMiddleware
from .routes import router
from .upstream import UpstreamClient, stamp_proxy_headers

logger = structlog.get_logger("httpbin_gateway")


def create_app(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    """Application factory (``uvicorn --factory``); tests pass a mocked ``transport``."""
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One pooled client for the whole process: keep-alive connections are reused.
        async with httpx.AsyncClient(
            base_url=str(settings.upstream_url),
            timeout=httpx.Timeout(
                connect=settings.upstream_connect_timeout,
                read=settings.upstream_read_timeout,
                write=settings.upstream_write_timeout,
                pool=settings.upstream_pool_timeout,
            ),
            limits=httpx.Limits(
                max_connections=settings.upstream_max_connections,
                max_keepalive_connections=settings.upstream_max_keepalive,
            ),
            headers={"User-Agent": f"httpbin-gateway/{__version__}"},
            event_hooks={"request": [stamp_proxy_headers]},
            transport=transport,
        ) as client:
            app.state.upstream = UpstreamClient(
                client,
                deadline=settings.upstream_deadline,
                max_attempts=settings.upstream_max_attempts,
            )
            logger.info("gateway.started", upstream=str(settings.upstream_url), version=__version__)
            yield
        logger.info("gateway.stopped")

    app = FastAPI(title="httpbin gateway", version=__version__, lifespan=lifespan)
    # Starlette wraps middleware in reverse order, so RequestContextMiddleware runs first
    # and a 413 from the body limit already carries the request id.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_body)
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    app.include_router(router)
    return app
