import uvicorn

from .config import Settings


def main() -> None:
    """Run uvicorn with the options the gateway relies on."""
    settings = Settings()
    uvicorn.run(
        "httpbin_gateway.main:create_app",
        factory=True,
        host=settings.listen_host,
        port=settings.listen_port,
        # The gateway is the first hop and extends X-Forwarded-For itself (like nginx's
        # $proxy_add_x_forwarded_for), so it needs the real TCP peer, not one uvicorn
        # rewrote from the same header.
        proxy_headers=False,
        access_log=False,  # replaced by RequestContextMiddleware
        log_config=None,  # create_app configures structured logging
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
