from typing import Literal

from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field can be overridden by the environment variable
    of the same name in upper case, e.g. ``UPSTREAM_URL``."""

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    listen_host: str = Field(default="127.0.0.1", description="The Docker image sets 0.0.0.0.")
    listen_port: int = Field(default=8000, ge=1, le=65535)
    upstream_url: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://httpbin:8080"),
        description="Base URL of httpbin. Defaults to the httpbin service from docker-compose.",
    )
    upstream_connect_timeout: float = Field(default=3.0, gt=0)
    upstream_read_timeout: float = Field(
        default=10.0, gt=0, description="Max silence between two reads, streaming included."
    )
    upstream_write_timeout: float = Field(default=10.0, gt=0)
    upstream_pool_timeout: float = Field(
        default=2.0, gt=0, description="How long to wait for a free pooled connection."
    )
    upstream_deadline: float = Field(
        default=15.0,
        gt=0,
        description="Hard limit for one upstream call, retries included, up to the response "
        "headers (buffered endpoints: up to the full body).",
    )
    upstream_max_attempts: int = Field(default=3, ge=1, le=10)
    upstream_max_connections: int = Field(default=100, ge=1)
    upstream_max_keepalive: int = Field(default=20, ge=0)
    max_request_body: int = Field(default=1024 * 1024, ge=0, description="Bytes; larger -> 413.")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
