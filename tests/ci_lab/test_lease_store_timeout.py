"""A lease whose stored manifest read meets a MinIO that accepts and never answers fails within the lease store
timeout instead of holding the lease handler past the worker's sixty second lease call."""

import socket
import threading
import time
from collections.abc import Iterator
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest
from botocore.exceptions import ReadTimeoutError

from scripts.ci_lab import scheduler
from scripts.ci_lab.leases import Leases
from scripts.ci_lab.units import Unit
from scripts.ci_lab.worker import TIMEOUT_SECONDS

BOUND_S = 20.0


@pytest.fixture
def stalled() -> Iterator[str]:
    """Yield the URL of a server that accepts every connection and never answers on it."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])
            except TimeoutError:
                continue

    acceptor = threading.Thread(target=accept, daemon=True)
    acceptor.start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}"
    stop.set()
    acceptor.join()
    for connection in held:
        connection.close()
    server.close()


def _leases(endpoint: str) -> Leases:
    environ = {
        scheduler.MINIO_ENDPOINT: endpoint,
        scheduler.MINIO_ACCESS_KEY: "access",
        scheduler.MINIO_SECRET_KEY: "secret",
        scheduler.MINIO_BUCKET: "lab",
    }
    unit = Unit("test", "test-v1-" + "a" * 64, ("tests/test_x.py",))
    requirement = SimpleNamespace(slots=1, memory_bytes=0, capabilities=frozenset[str]())
    job = SimpleNamespace(id="job", head="h", unit=unit, base="", grader="", graded_commit="", requirement=requirement)
    queue = SimpleNamespace(
        offer=lambda *_: None, ordered=lambda: iter(["job"]), job=lambda _: job, claim=lambda *_: True
    )
    manifests = partial(scheduler.stored_manifest, scheduler.storage(environ, scheduler.LEASE_STORE_LIMITS))
    return Leases(
        cast(Any, queue),
        60_000,
        lambda: int(time.time() * 1000),
        lambda ms: time.sleep(ms / 1000),
        500,
        manifests=manifests,
    )


@pytest.mark.wall_clock
@pytest.mark.feature("lab-lease-manifest-store-bounded")
def test_a_lease_fails_within_its_store_timeout_when_minio_stalls(stalled: str) -> None:
    leases = _leases(stalled)
    started = time.monotonic()
    with pytest.raises(ReadTimeoutError):
        leases.lease("worker", 4, frozenset(), 1_000)
    elapsed = time.monotonic() - started
    assert elapsed < BOUND_S < TIMEOUT_SECONDS


@pytest.mark.feature("lab-lease-manifest-store-bounded")
def test_building_the_lease_store_client_leaves_the_shared_limits_unchanged() -> None:
    _leases("http://127.0.0.1:1")
    assert scheduler.LEASE_STORE_LIMITS == {
        "connect_timeout": 5,
        "read_timeout": 5,
        "retries": {"total_max_attempts": 1},
    }
