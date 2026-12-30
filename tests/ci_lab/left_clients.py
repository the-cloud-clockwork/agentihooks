"""The NATS clients a lab test opens and the check that it left none of them open."""

import threading
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

import pytest

from scripts.events import nats
from scripts.events.config import BusConfig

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


@contextmanager
def closing() -> Iterator[None]:
    """Close every NATS bus opened in the block at its end, also one the lab dropped when a bucket was missing."""
    open_bus = nats.open_bus
    with ExitStack() as opened, pytest.MonkeyPatch.context() as patched:

        def recorded(config: BusConfig) -> nats.NatsBus:
            bus = open_bus(config)
            opened.callback(bus.close)
            assert bus._loop.thread in _open_clients(), "none_left does not see an open client"
            return bus

        patched.setattr(nats, "open_bus", recorded)
        yield
