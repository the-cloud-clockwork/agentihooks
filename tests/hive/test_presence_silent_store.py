"""The presence beats of a hive while a real NATS server answers once, falls silent and answers again."""

import contextlib
import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.events import factory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.hive import lanes, presence
from scripts.swarm import commands
from scripts.swarm import store as swarm_store
from tests.events.nats_server import running
from tests.inbox.test_outbox_nats import Server

EVERY_S = 2.0
LIMIT_S = 1.0
CLOSE_S = 0.4
SLACK_S = 0.25
HIVE = "hive-a"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    store = tmp_path / "nats"
    with running(store) as url:
        [ports] = Path(f"{store}-ports").glob("*.ports")
        found = Server(url, int(ports.stem.rpartition("_")[2]))
        try:
            yield found
        finally:
            found.answer()


@pytest.fixture
def records(server: Server, monkeypatch: pytest.MonkeyPatch) -> Iterator[Bus]:
    """The hub's own connection, which made the presence bucket and reads it once the server answers again."""
    monkeypatch.setattr(presence, "BEAT_SECONDS", EVERY_S)
    monkeypatch.setattr(presence, "BEAT_LIMIT_S", LIMIT_S, raising=False)
    monkeypatch.setattr(presence, "CLOSE_LIMIT_S", CLOSE_S, raising=False)
    monkeypatch.setattr(swarm_store, "connect", lambda: "store")
    monkeypatch.setattr(commands, "hive_id", lambda: HIVE)
    monkeypatch.setattr(lanes.readiness, "Source", lambda store: SimpleNamespace(slugs=lambda: ["a"]))
    bus = factory.open_bus(BusConfig(backend="nats", url=server.url))
    bus.state(presence.BUCKET)
    try:
        yield bus
    finally:
        with contextlib.suppress(TimeoutError):
            bus.close()


def beats(server: Server, count: int, silent: range) -> list[tuple[float, float]]:
    """Runs ``count`` beats, the server stopped during the ``silent`` ones, and returns how long each beat took and the
    wait it asked for after it."""
    done: list[tuple[float, float]] = []
    started = time.monotonic()

    def wait(seconds: float) -> None:
        nonlocal started
        done.append((time.monotonic() - started, seconds))
        if len(done) == silent.start:
            server.stall()
        if len(done) == silent.stop:
            server.answer()
        started = time.monotonic()

    environ = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": server.url}
    lanes._present(environ, lambda: len(done) < count, wait)
    return done


def beaten(records: Bus) -> tuple[int, int]:
    entry = records.state(presence.BUCKET).get(HIVE)
    assert entry is not None
    return entry.revision, json.loads(entry.value)["heartbeat_ms"]


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
@pytest.mark.wall_clock
def test_a_store_silent_after_its_first_answer_ends_each_beat_in_time_and_the_next_beat_lands(
    server: Server, records: Bus, capsys: pytest.CaptureFixture[str]
) -> None:
    done = beats(server, 4, silent=range(1, 3))

    assert len(done) == 4
    for took, wait in done:
        assert took < EVERY_S
        assert took + wait == pytest.approx(EVERY_S, abs=SLACK_S)
    ended = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hive presence beat ended")]
    assert len(ended) == 2
    assert all("TimeoutError" in line for line in ended)
    revision, heartbeat_ms = beaten(records)
    assert revision == 2
    assert not presence.lost(records, HIVE, heartbeat_ms + presence.TTL_MS - 1)


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
@pytest.mark.wall_clock
def test_a_store_silent_past_the_limit_leaves_the_last_record_and_the_hive_is_lost(
    server: Server, records: Bus
) -> None:
    beats(server, 3, silent=range(1, 3))

    revision, heartbeat_ms = beaten(records)
    assert revision == 1
    assert presence.lost(records, HIVE, heartbeat_ms + presence.TTL_MS)
