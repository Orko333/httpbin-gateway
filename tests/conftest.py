from collections.abc import Iterator

import pytest
import stamina


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def no_retry_backoff() -> Iterator[None]:
    """Keep the configured number of attempts, skip the sleeps between them."""
    with stamina.set_testing(True, attempts=10, cap=True):
        yield
