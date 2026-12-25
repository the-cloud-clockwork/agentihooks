"""scripts.swarm.store's one client per process: cached by pid, pinged fresh before every handoff."""

import os
from collections.abc import Callable, Iterator
from inspect import unwrap
from pathlib import Path
from typing import cast

import pytest

from scripts.inbox import record_client
from scripts.storage.errors import StoreGone
from scripts.swarm import store
from tests.conftest import _isolate_real_user_paths
from tests.store_double import StoreServer

ENVIRON = {
    "AGENTIHOOKS_SWARM_REDIS_URL": "",
    "AGENTIHOOKS_HIVE_REDIS_URL": "",
    "REDIS_URL": "",
    "AGENTIHOOKS_SWARM_STORE": "records",
}


@pytest.fixture(autouse=True)
def _cleared() -> Iterator[None]:
    store._pooled_client.cache_clear()
    yield
    store._pooled_client.cache_clear()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> StoreServer:
    made = StoreServer()
    monkeypatch.setattr(record_client, "open_records", made.records)
    return made


def test_a_process_keeps_one_client_across_calls(server: StoreServer) -> None:
    first = store.redis_client(dict(ENVIRON))
    second = store.redis_client(dict(ENVIRON))

    assert second is first
    first.set("probe", "1")
    assert second.get("probe") == "1"


def test_a_child_process_does_not_reuse_the_parents_client(
    server: StoreServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getpid", lambda: 100)
    first = store.redis_client(dict(ENVIRON))
    monkeypatch.setattr(os, "getpid", lambda: 101)
    second = store.redis_client(dict(ENVIRON))

    assert second is not first
    monkeypatch.setattr(os, "getpid", lambda: 100)
    assert store.redis_client(dict(ENVIRON)) is first


def test_a_test_starts_without_the_client_an_earlier_one_opened(
    server: StoreServer, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    earlier = store.redis_client(dict(ENVIRON))
    root = tmp_path / "nested"
    root.mkdir()
    setup = cast(
        Callable[[Path, pytest.MonkeyPatch, pytest.FixtureRequest], Iterator[None]], unwrap(_isolate_real_user_paths)
    )

    with pytest.MonkeyPatch.context() as isolated:
        fixture = setup(root, isolated, request)
        next(fixture)
        next(fixture, None)

    assert store.redis_client(dict(ENVIRON)) is not earlier


def test_the_client_is_pinged_fresh_before_every_handoff(server: StoreServer) -> None:
    kept = store.redis_client(dict(ENVIRON))
    server.connected = False

    with pytest.raises(StoreGone):
        store.redis_client(dict(ENVIRON))
    assert store._pooled_client(os.getpid()) is kept
