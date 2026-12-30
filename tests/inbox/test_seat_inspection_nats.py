import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from nats.js.client import JetStreamContext

from scripts.events.bus import Bus
from scripts.events.config import BACKEND_ENV, SCOPED_ENV, URL_ENV, BusConfig, QueuePolicy
from scripts.events.nats import NatsBus, open_bus
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.events.redis_state import AtomicStateStore
from scripts.inbox.bus import Message, SeatInbox
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.seats import SeatRegistry
from scripts.scheduler.core import Scheduler, bucket
from scripts.swarm import seat_crons
from scripts.swarm.store import RedisStore
from tests.events.nats_server import running

pytestmark = pytest.mark.feature("seat-consumer-read")
SEAT = "eng-1@inspection"
PRIVATE = "message-and-credential-sentinel"


@pytest.fixture(params=[False, True], ids=["root", "scoped"])
def server(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[tuple[NatsBus, StoreClient, dict[str, str]]]:
    with running(tmp_path / "nats") as url:
        config = BusConfig(backend="nats", url=url, scoped=request.param, queue=QueuePolicy(ack_wait_ms=60000))
        bus = open_bus(config)
        records = Answering(bus, BUCKET, LOGIN_BUCKET)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        client = StoreClient(lambda: records)
        SeatRegistry(client).occupy(SEAT, "old-session", 1)
        shared = seat_crons.document(RedisStore(client), "inspection")
        host = Scheduler(AtomicStateStore(client, bucket()))
        for scheduler, suffix in ((shared, "shared"), (host, "host")):
            entries = {}
            for kind, state, address in (
                ("timer", "ready", SEAT),
                ("cron", "pending", SEAT),
                ("stopwatch", "active", SEAT),
                ("timer", "ready", "eng-2@inspection"),
                ("timer", "cancelled", SEAT),
            ):
                name = f"{suffix}-{kind}-{state}-{address}"
                entries[name] = {
                    "id": name,
                    "kind": kind,
                    "state": state,
                    "payload": PRIVATE,
                    "due": 2000000000.0,
                    "slots": [{"kind": "inbox", "address": address}],
                }
            scheduler.state.create(scheduler.name("entries"), json.dumps({"entries": entries}).encode())
        environ = {BACKEND_ENV: "nats", URL_ENV: url, SCOPED_ENV: "1" if request.param else "0"}
        try:
            yield bus, client, environ
        finally:
            bus.close()


def snapshot(bus: NatsBus) -> dict[str, Any]:
    streams = bus._loop.run(bus._js.streams_info())
    return {
        stream.config.name: (
            stream.state.as_dict(),
            [
                (info.name, info.created, info.delivered.as_dict(), info.ack_floor.as_dict())
                for info in bus._loop.run(bus._js.consumers_info(stream.config.name))
            ],
        )
        for stream in streams
    }


@pytest.mark.feature("seat-consumer-read")
def test_existing_consumer_and_raw_timer_reads_preserve_state(
    server: tuple[NatsBus, StoreClient, dict[str, str]],
) -> None:
    bus, client, environ = server
    consumer = SeatInbox(cast(Bus, bus), "inspection").consumer(SEAT, "old-session")
    before = snapshot(bus)
    reader = open_bus(replace(BusConfig.from_environ(environ), provision=False))
    try:
        assert SeatRegistry(client).occupant(SEAT).occupant == "old-session"
        shared = seat_crons.document(RedisStore(client), "inspection")
        assert shared.state.get(shared.name("entries")) is not None
        assert consumer.durable == SeatInbox(cast(Bus, bus), "inspection").consumer(SEAT, "successor").durable
    finally:
        reader.close()
    assert snapshot(bus) == before


@pytest.mark.feature("seat-consumer-read")
def test_status_reads_leave_real_consumers_and_records_unchanged(
    server: tuple[NatsBus, StoreClient, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.inbox import cli, inspection

    bus, _, environ = server
    mail = SeatInbox(cast(Bus, bus), "inspection")
    consumer = mail.consumer(SEAT, "old-session")
    mail.send(SEAT, Message("private-item", "sender", PRIVATE))
    assert len(consumer.fetch(1, 1000)) == 1
    before = snapshot(bus)
    expected = inspection.read(SEAT, environ)
    assert inspection.read(SEAT, environ) == expected
    assert expected["session"] == "old-session"
    assert expected["consumer"]["name"]
    assert expected["consumer"]["created"]
    assert expected["consumer"]["delivered"]["consumer_seq"] == 1
    assert expected["consumer"]["ack_floor"]["consumer_seq"] == 0
    assert len(expected["timers"]) == 6
    assert {row["state"] for row in expected["timers"]} == {"ready", "pending", "active"}
    for row in expected["timers"]:
        assert set(row) == {"id", "kind", "state", "due"}
        assert row["due"] == 2000000000.0
    for key, value in environ.items():
        monkeypatch.setenv(key, value)

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("status entered the ordinary inbox or delivery path")

    monkeypatch.setattr(cli, "connected", forbidden)
    monkeypatch.setattr(cli, "identity", forbidden)
    monkeypatch.setattr(SeatInbox, "consumer", forbidden)
    for name in (
        "publish",
        "add_consumer",
        "delete_consumer",
        "add_stream",
        "update_stream",
        "delete_stream",
        "delete_msg",
    ):
        monkeypatch.setattr(JetStreamContext, name, forbidden)
    assert cli.main(["inbox", "--of", SEAT, "--status"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == expected
    assert not output.err
    assert PRIVATE not in output.out
    assert "eng-2@inspection" not in output.out
    assert snapshot(bus) == before


@pytest.mark.feature("seat-consumer-read")
def test_successor_changes_only_the_bound_session_in_status(
    server: tuple[NatsBus, StoreClient, dict[str, str]],
) -> None:
    from scripts.inbox import inspection

    bus, client, environ = server
    consumer = SeatInbox(cast(Bus, bus), "inspection").consumer(SEAT, "old-session")
    first = inspection.read(SEAT, environ)
    SeatRegistry(client).occupy(SEAT, "new-session", 2)
    assert SeatInbox(cast(Bus, bus), "inspection").consumer(SEAT, "new-session").durable == consumer.durable
    before = snapshot(bus)
    second = inspection.read(SEAT, environ)
    assert first.pop("session") == "old-session"
    assert second.pop("session") == "new-session"
    assert first == second
    assert snapshot(bus) == before


@pytest.mark.feature("seat-consumer-read")
def test_missing_consumer_is_reported_without_provisioning(
    server: tuple[NatsBus, StoreClient, dict[str, str]],
) -> None:
    from scripts.inbox import inspection

    bus, _, environ = server
    before = snapshot(bus)
    found = inspection.read("eng-9@missing", environ)
    assert found == {"seat": "eng-9@missing", "session": "", "consumer": None, "timers": []}
    assert snapshot(bus) == before


@pytest.mark.feature("seat-consumer-read")
@pytest.mark.parametrize("host_scope", ["root", "swarm", "hive"])
@pytest.mark.parametrize("present", ["document", "bucket", "absent"])
def test_bus_host_timers_follow_configured_scope_without_writes(
    server: tuple[NatsBus, StoreClient, dict[str, str]],
    host_scope: str,
    present: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.events import scheduler_state
    from scripts.inbox import inspection
    from scripts.swarm.keyspace import ROOT

    bus, _, environ = server
    environ = {
        **environ,
        scheduler_state.BACKEND_ENV: "bus",
        "AGENTIHOOKS_DEPLOYMENT": "fleet",
        "AGENTIHOOKS_HIVE_ID": "inspection-host",
    }
    if host_scope == "swarm":
        environ["AGENTIHOOKS_SWARM"] = "inspection"
    if host_scope == "hive":
        environ["AGENTIHOOKS_HIVE_ID"] = "another-host"
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "wrong-ambient-host")
    config = BusConfig.from_environ(environ)
    host_bus = open_bus(replace(config, scoped=False))
    try:
        if present != "absent":
            selected = bus.for_swarm("inspection") if config.scoped and host_scope == "swarm" else host_bus
            host = Scheduler(
                selected.state(bucket(environ)),
                namespace=f"{ROOT}:hive:{environ['AGENTIHOOKS_HIVE_ID']}:scheduler:{Scheduler().machine}",
            )
            if present == "document":
                entry = {
                    "id": "native-host-timer",
                    "kind": "timer",
                    "state": "ready",
                    "due": 2000000001.0,
                    "payload": PRIVATE,
                    "slots": [{"kind": "inbox", "address": SEAT}],
                }
                host.state.create(host.name("entries"), json.dumps({"entries": {entry["id"]: entry}}).encode())
        before = snapshot(bus)
        result = inspection.read(SEAT, environ)
        assert inspection.read(SEAT, environ) == result
        ids = {row["id"] for row in result["timers"]}
        assert ("native-host-timer" in ids) == (present == "document")
        assert len(result["timers"]) == (4 if present == "document" else 3)
        assert PRIVATE not in json.dumps(result)
        assert snapshot(bus) == before
    finally:
        host_bus.close()
