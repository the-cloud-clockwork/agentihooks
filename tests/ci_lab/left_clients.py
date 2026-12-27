"""The NATS clients a lab test opens and the check that it left none of them open."""

import threading
from collections.abc import Iterator

import pytest

CLIENT_THREAD = "agentihooks-nats-bus"


def _open_clients() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate() if thread.name == CLIENT_THREAD}


@pytest.fixture(autouse=True)
def none_left() -> Iterator[None]:
    """Fail a test that ends with a NATS client open: it tries its dead port until the test process ends."""
    before = _open_clients()
    yield
    left = len(_open_clients() - before)
    assert left == 0, f"the test left {left} NATS clients open"
