import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.events import factory, scheduler_state, state
from scripts.events.config import BACKEND_ENV, ROOT_BUS_FILE, URL_ENV
from scripts.routing import place
from scripts.storage.errors import NoSettings

pytestmark = pytest.mark.unit
STORES = (*state.FLEET_BUCKETS, "fencing", "counters", "work", "scheduler")


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Mock]:
    for key in tuple(os.environ):
        if key.startswith("AGENTIHOOKS_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv(state.BACKEND_ENV, "bus")
    opened = Mock()
    monkeypatch.setattr(factory, "open_bus", opened)
    state.forget()
    scheduler_state._bus.cache_clear()
    yield opened
    state.forget()
    scheduler_state._bus.cache_clear()


def saved(tmp_path: Path, backend: str = "nats") -> None:
    target = tmp_path / ROOT_BUS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{BACKEND_ENV}={backend}\n{URL_ENV}=nats://saved.test:4222\n")


def open_store(bucket: str) -> None:
    if bucket == "scheduler":
        scheduler_state.open_scheduler_state(bucket)
    elif bucket in state.FLEET_BUCKETS:
        state.open_state(bucket, {**os.environ, state.BUS_BUCKETS_ENV: bucket})
    else:
        state.for_store(Mock(), bucket)


@pytest.mark.parametrize("bucket", STORES)
@pytest.mark.parametrize("backend", ["memory", "nats"])
@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_explicit_bus_settings_win(
    bus: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bucket: str, backend: str
) -> None:
    saved(tmp_path)
    monkeypatch.setenv(BACKEND_ENV, backend)
    monkeypatch.setenv(URL_ENV, "nats://process.test:4222")
    open_store(bucket)
    config = bus.call_args.args[0]
    assert config.backend == backend
    assert config.url == "nats://process.test:4222"


@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_saved_bus_does_not_change_redis_selection(bus: Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved(tmp_path)
    monkeypatch.delenv(state.BACKEND_ENV)
    assert state.backend() == "redis"
    assert scheduler_state.backend() == "redis"
    bus.assert_not_called()


@pytest.mark.parametrize("bucket", STORES)
@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_no_bus_settings_use_saved_root_hive(bus: Mock, tmp_path: Path, bucket: str) -> None:
    saved(tmp_path)
    open_store(bucket)
    config = bus.call_args.args[0]
    assert config.backend == "nats"
    assert config.url == "nats://saved.test:4222"
    if bucket in state.FLEET_BUCKETS:
        bus.return_value.state.assert_called_once_with(bucket, fleet=True)


@pytest.mark.parametrize("bucket", STORES)
@pytest.mark.parametrize("saved_backend", [None, "memory"])
@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_no_durable_settings_refuses_private_memory(
    bus: Mock, tmp_path: Path, bucket: str, saved_backend: str | None
) -> None:
    if saved_backend:
        saved(tmp_path, saved_backend)
    with pytest.raises(NoSettings, match="shared store.*root hive"):
        open_store(bucket)
    bus.assert_not_called()


@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_routing_reports_missing_settings_instead_of_local_fallback(bus: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "routing")
    with pytest.raises(NoSettings, match="shared store.*root hive"):
        place.policy("codex", os.environ)
    bus.assert_not_called()
