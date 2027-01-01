"""How a hook opens the swarm's keys and what it remembers when that fails, with a stand in for the server."""

import os
import ssl
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import nats, tls_first
from scripts.events.config import BusConfig
from scripts.inbox import hook_records
from scripts.inbox.record_client import BUCKET, LOGIN_BUCKET
from scripts.storage.errors import StoreGone

pytestmark = pytest.mark.unit

CONFIG = BusConfig(backend="nats", url="nats://hub", provision=False)


@pytest.fixture
def remembered(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    found: list[str] = []
    monkeypatch.setattr(hook_records, "_remember", found.append)
    monkeypatch.setattr(hook_records, "_settings", lambda: CONFIG)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    hook_records._opened.cache_clear()
    yield found
    hook_records._opened.cache_clear()


@pytest.mark.feature("hooks-follow-the-records")
def test_a_silent_server_is_left_alone_for_fifteen_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    assert not hook_records._recently("nats://hub")
    tls_first.remember("nats://hub")
    assert hook_records._recently("nats://hub")
    assert not hook_records._recently("nats://other")
    before = time.time() - 60
    os.utime(tls_first.mark("nats://hub"), (before, before))
    assert not hook_records._recently("nats://hub")
    assert hook_records._recently("nats://hub", 600)


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_opens_the_nats_bus_of_its_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    open_bus = Mock(return_value="the bus")
    monkeypatch.setattr(nats, "open_bus", open_bus)
    assert hook_records._connected(CONFIG) == "the bus"
    open_bus.assert_called_once_with(CONFIG)


@pytest.mark.feature("hook-redis-reuse")
def test_a_hook_waits_a_second_at_most_and_creates_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE", "records")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", "nats://hub:4222")
    settings = hook_records._settings()
    assert settings.url == "nats://hub:4222"
    assert settings.connect_s == hook_records.CONNECT_S
    assert 0 < hook_records.CONNECT_S <= 1 and 0 < hook_records.ANSWER_S <= 1
    assert not settings.provision


@pytest.mark.feature("hooks-follow-the-records")
def test_a_hook_reads_both_buckets_over_the_one_bus_it_opened(
    monkeypatch: pytest.MonkeyPatch, remembered: list[str]
) -> None:
    bus = Mock(_config=CONFIG)
    connected = Mock(return_value=bus)
    monkeypatch.setattr(hook_records, "_connected", connected)
    brief = hook_records._opened("url", "login", 1)
    connected.assert_called_once_with(CONFIG)
    assert (brief._bus, brief._url, brief._login) == (bus, "url", "login")
    assert (brief.records.bucket, brief.logins.records.bucket) == (BUCKET, LOGIN_BUCKET)
    assert remembered == []


@pytest.mark.feature("confirm-never-holds-prompt")
def test_two_steps_that_open_the_store_at_once_share_one_connection(
    monkeypatch: pytest.MonkeyPatch, remembered: list[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", "nats://hub:4222")
    monkeypatch.setattr(hook_records, "_recently", Mock(return_value=False))
    made: list[Any] = []

    def connected(config: BusConfig) -> Any:
        made.append(Mock(_config=config))
        time.sleep(0.2)
        return made[-1]

    monkeypatch.setattr(hook_records, "_connected", connected)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: hook_records.open_briefly(), range(2))
    assert first is second
    assert len(made) == 1
    assert remembered == []


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize(
    ("error", "kept", "told"),
    [
        (OSError("no route"), "url gave one hook no answer", "nats is unreachable: no route"),
        (ssl.SSLError("bad certificate"), "login", "nats is unreachable: ('bad certificate',)"),
        (RuntimeError("closed"), "login", "nats is unreachable: closed"),
        (ValueError("bad seed"), "login", "this session's NATS login is malformed: ValueError"),
    ],
)
def test_a_failed_opening_leaves_the_server_or_only_the_login_alone(
    monkeypatch: pytest.MonkeyPatch, remembered: list[str], error: Exception, kept: str, told: str
) -> None:
    refused: Any = Mock(side_effect=error)
    monkeypatch.setattr(hook_records, "_connected", refused)
    with pytest.raises(StoreGone) as gone:
        hook_records._opened("url", "login", 1)
    assert str(gone.value) == told
    assert gone.value.__cause__ is error
    assert remembered == [kept]


@pytest.mark.feature("hooks-follow-the-records")
def test_a_login_that_cannot_be_read_is_left_alone(monkeypatch: pytest.MonkeyPatch, remembered: list[str]) -> None:
    error = TimeoutError()
    monkeypatch.setattr(hook_records, "_settings", Mock(side_effect=error))
    with pytest.raises(StoreGone) as gone:
        hook_records._opened("url", "login", 1)
    assert str(gone.value) == "this session's NATS login cannot be read: TimeoutError"
    assert gone.value.__cause__ is error
    assert remembered == ["login"]
