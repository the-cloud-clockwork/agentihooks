import asyncio
import threading
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any, cast

import pytest
from nats.aio.msg import Msg
from nats.js.api import ConsumerInfo
from nats.js.errors import NotFoundError

from scripts.events import nats, nats_readers
from scripts.events.bus import Consumer
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.subjects import consumer_name, stream_name, subject
from scripts.hive import nats_grant
from tests.events.test_nats_open_swarms import started
from tests.events.test_scoped_nats import event
from tests.hive.test_nats_grant import _signed  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit
DURABLE = "hub-reader-proof"
TOPIC = "swarm.*.execution.started"
POLICY = QueuePolicy(max_deliver=20, ack_wait_ms=60_000)
RETIRING = "agentihooks-hub-reader-retire"
HOUR_MS = 3_600_000
COUNTED_S = 10


def retired() -> None:
    """Wait for the retirements now at work beside the rounds."""
    for thread in threading.enumerate():
        if thread.name == RETIRING:
            thread.join(60)
            assert not thread.is_alive()


def received(reader: Consumer | nats.NatsConsumer) -> list[str]:
    deliveries = reader.fetch(10, 2000)
    for delivery in deliveries:
        delivery.ack()
    return [delivery.event.id for delivery in deliveries]


def signed_in(signer: Any, deletes: bool) -> nats.NatsBus:
    """A hub's bus with the login a live hub has, which may delete no reader unless it is given that right."""
    claims = nats_grant.controller_claims()
    if deletes:
        claims["pub"]["allow"].append("$JS.API.CONSUMER.DELETE.>")
    login = _signed(signer, "hub", claims)
    return nats.open_bus(BusConfig(backend="nats", url=signer.url, scoped=True, credentials=login, queue=POLICY))


def selected(bus: nats.NatsBus, states: dict[str, str]) -> None:
    select: Callable[..., None] = getattr(bus, "select_swarms", lambda *_: None)
    select(lambda swarms: {swarm: states.get(swarm) for swarm in swarms}, (DURABLE,))


def information(bus: nats.NatsBus, swarm: str, durable: str | None = None) -> ConsumerInfo | None:
    raw = cast(Any, bus)
    try:
        return raw._loop.run(raw._js.consumer_info(stream_name(swarm, "EVENTS"), consumer_name(durable or DURABLE)))
    except NotFoundError:
        return None


def counted(bus: nats.NatsBus, swarm: str, sequence: int) -> ConsumerInfo:
    """The hub's reader once the server counted its acknowledgement of SEQUENCE, which is sent and never answered."""
    stop = time.monotonic() + COUNTED_S
    while True:
        info = information(bus, swarm)
        assert info is not None and info.ack_floor is not None
        if info.ack_floor.stream_seq >= sequence or time.monotonic() >= stop:
            assert info.ack_floor.stream_seq == sequence
            return info
        time.sleep(0.05)


def publish(bus: nats.NatsBus, swarm: str, identity: str) -> None:
    assert bus.events.publish(subject(swarm, "execution", "started"), event(swarm, identity))


def position_key(swarm: str) -> str:
    return f"reader-position.{stream_name(swarm, 'EVENTS')}.{consumer_name(DURABLE)}"


@pytest.mark.feature("handled-reader-positions")
@pytest.mark.parametrize("present", [True, False])
def test_ended_reader_retirement_batches_initial_floors_and_preserves_resume(
    signer: Any, present: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.events.nats_names import LEGACY_CONSUMER

    states = {"ending": "running"}
    with closing(started(signer)) as hub:
        publish(hub, "ending", "acknowledged")
        selected(hub, states)
        if present:
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert received(reader) == ["acknowledged"]
            counted(hub, "ending", 1)
        key = position_key("ending")
        checkpoints = cast(Any, hub)._readers._checkpoints
        reads, batches = [], []
        for store in checkpoints:
            store.create(key, b"1")
            read, batch = Mock(wraps=store.get), Mock(wraps=store.get_many)
            monkeypatch.setattr(store, "get", read)
            monkeypatch.setattr(store, "get_many", batch)
            reads.append(read)
            batches.append(batch)
        states["ending"] = "stopped"
        assert hub.open_swarms(20) == {}
        retired()
        assert information(hub, "ending") is None
        names = {consumer_name(DURABLE)}
        if LEGACY_CONSUMER.fullmatch(DURABLE):
            names.add(DURABLE)
        for read, batch in zip(reads, batches, strict=True):
            batch.assert_called_once_with([key])
            assert sum(call.args == (key,) for call in read.call_args_list) == len(names)
        states["ending"] = "running"
        publish(hub, "ending", "next")
        reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
        assert received(reader) == ["next"]


@pytest.mark.feature("handled-reader-positions")
def test_retired_positions_are_saved_only_in_leases(signer: Any) -> None:
    states = {"ending": "running"}
    with closing(started(signer)) as hub:
        publish(hub, "ending", "acknowledged")
        selected(hub, states)
        reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
        assert received(reader) == ["acknowledged"]
        counted(hub, "ending", 1)
        states["ending"] = "stopped"
        assert reader.fetch(10, 2000) == []
        retired()
        assert hub.state("hub-versions").get(position_key("ending")) is None
        saved = hub.state("hub-leases").get(position_key("ending"))
        assert saved is not None and saved.value == b"1"


@pytest.mark.feature("handled-reader-positions")
def test_start_leaves_legacy_positions_unchanged_when_the_ended_reader_is_gone(signer: Any) -> None:
    states = {"ending": "stopped"}
    with closing(started(signer)) as old:
        publish(old, "ending", "acknowledged")
        legacy = old.state("hub-versions")
        revision = legacy.create(position_key("ending"), b"1")
        with closing(started(signer)) as hub:
            selected(hub, states)
            assert hub.open_swarms(20) == {}
            retired()
            assert information(hub, "ending") is None
            saved = hub.state("hub-versions").get(position_key("ending"))
            assert saved is not None and saved.value == b"1" and saved.revision == revision
            assert hub.state("hub-leases").get(position_key("ending")) is None


@pytest.mark.feature("handled-reader-positions")
def test_reopen_keeps_the_floor_without_a_legacy_position(signer: Any) -> None:
    states = {"ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "ending", "acknowledged")
        selected(old, states)
        reader = old.events.consumer(DURABLE, TOPIC, POLICY)
        assert received(reader) == ["acknowledged"]
        counted(old, "ending", 1)
        publish(old, "ending", "pending")
        states["ending"] = "stopped"
        assert reader.fetch(10, 2000) == []
        retired()
        assert old.state("hub-versions").get(position_key("ending")) is None
        with closing(started(signer)) as hub:
            selected(hub, {"ending": "running"})
            reopened = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert received(reopened) == ["pending"]
            counted(hub, "ending", 2)
            assert reopened.fetch(1, 150) == []


@pytest.mark.parametrize(("legacy", "lasting"), [(1, 2), (2, 1)])
@pytest.mark.feature("handled-reader-positions")
def test_resume_uses_only_the_lasting_position(signer: Any, legacy: int, lasting: int) -> None:
    with closing(started(signer)) as old:
        identities = ["first", "second", "pending"]
        for identity in identities:
            publish(old, "ending", identity)
        old.state("hub-versions").create(position_key("ending"), str(legacy).encode())
        old.state("hub-leases").create(position_key("ending"), str(lasting).encode())
        with closing(started(signer)) as hub:
            selected(hub, {"ending": "running"})
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert received(reader) == identities[lasting:]


@pytest.mark.feature("handled-reader-positions")
def test_missing_reader_markers_stay_in_the_legacy_store(signer: Any) -> None:
    with closing(started(signer)) as hub:
        publish(hub, "active", "active")
        publish(hub, "missing", "unknown")
        selected(hub, {"active": "running"})
        assert hub.open_swarms(20) == {}
        key = f"reader-missing.{'missing'.encode().hex()}"
        assert hub.state("hub-versions").get(key) is not None
        assert hub.state("hub-leases").get(key) is None


@pytest.mark.feature("handled-reader-positions")
def test_a_saved_reader_position_moves_forward_in_place() -> None:
    from scripts.events import memory

    stream = stream_name("ending", "EVENTS")
    key = f"reader-position.{stream}.{consumer_name(DURABLE)}"
    with closing(memory.open_bus(BusConfig())) as hub:
        old, lasting = hub.state("hub-versions"), hub.state("hub-leases")
        first = lasting.create(key, b"3")
        readers: Any = nats_readers.Readers(asyncio.run, cast(Any, None), old, lambda swarms: {}, (DURABLE,), lasting)
        readers._save_position(key, 5)
        saved = lasting.get(key)
        assert saved is not None
        assert saved.value == b"5"
        assert saved.revision > first
        assert old.get(key) is None
        assert readers.resume(stream, DURABLE) == 6


@pytest.mark.feature("handled-reader-positions")
def test_reader_positions_fresh_check_passes() -> None:
    from scripts.feature_checks import reader_positions
    from scripts.feature_checks.registered.reader_positions import check

    assert check is reader_positions.kept
    assert check()


@pytest.mark.parametrize("method", ["_save_position", "resume"])
@pytest.mark.feature("handled-reader-positions")
def test_reader_positions_fresh_check_rejects_lost_copy_or_resume(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    from scripts.feature_checks.registered.reader_positions import check

    monkeypatch.setattr(nats_readers.Readers, method, lambda *args: None)
    assert not check()


@pytest.mark.feature("handled-reader-positions")
def test_a_concurrent_lasting_writer_keeps_the_higher_floor_without_legacy_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.events import memory
    from scripts.events.bus import StateConflict

    with closing(memory.open_bus(BusConfig())) as bus:
        old, lasting = bus.state("hub-versions"), bus.state("hub-leases")
        key = position_key("ending")
        create = lasting.create

        def raced(name: str, value: bytes) -> int:
            create(name, b"7")
            raise StateConflict("another hub saved first")

        def refused(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("legacy position accessed")

        monkeypatch.setattr(lasting, "create", raced)
        for method in ("get", "create", "update", "delete"):
            monkeypatch.setattr(old, method, refused)
        readers: Any = nats_readers.Readers(asyncio.run, cast(Any, None), old, lambda swarms: {}, (DURABLE,), lasting)
        readers._save_position(key, 5)
        saved = lasting.get(key)
        assert saved is not None and saved.value == b"7"
        assert readers.resume(stream_name("ending", "EVENTS"), DURABLE) == 8


@pytest.mark.feature("handled-reader-positions")
def test_a_failed_lasting_write_keeps_the_reader_for_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import memory
    from scripts.events.bus import StateConflict
    from scripts.feature_checks.reader_positions import Server

    with closing(memory.open_bus(BusConfig())) as bus:
        old, lasting = bus.state("hub-versions"), bus.state("hub-leases")
        server: Any = Server()
        server.gone = False

        def refused(key: str, value: bytes) -> int:
            raise StateConflict("held")

        monkeypatch.setattr(lasting, "create", refused)
        readers: Any = nats_readers.Readers(asyncio.run, server, old, lambda swarms: {}, (DURABLE,), lasting)
        with pytest.raises(StateConflict):
            readers._remove(stream_name("ending", "EVENTS"), DURABLE, consumer_name(DURABLE))
        assert not server.gone


@pytest.mark.parametrize("terminal", ["stopped", "drained"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_a_hub_start_opens_running_readers_only_and_reopen_restores_them(signer: Any, terminal: str) -> None:
    states = {"running": "running", "ended": terminal}
    with closing(started(signer)) as old:
        publish(old, "running", "active")
        publish(old, "ended", "ended")
        with closing(started(signer)) as hub:
            selected(hub, states)
            assert hub.open_swarms(20) == {}
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            deliveries = reader.fetch(10, 2000)
            assert {delivery.event.swarm for delivery in deliveries} == {"running"}
            retired()
            assert information(hub, "ended") is None
            assert information(hub, "running") is not None
            for delivery in deliveries:
                delivery.ack()
            states["ended"] = "running"
            reopened = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in reopened] == ["ended"]
            assert information(hub, "ended") is not None
            for delivery in reopened:
                delivery.ack()


@pytest.mark.parametrize("durable", [DURABLE, "hub-proof/encoded"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_ending_removes_only_hub_readers_and_restart_replays_pending_events(
    signer: Any, durable: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{__name__}.DURABLE", durable)
    states = {"active": "running", "ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "ending", "acknowledged")
        outsider = old.for_swarm("ending").events.consumer("hub_reader_proof", TOPIC)
        assert outsider.fetch(1, 2000)
        with closing(started(signer)) as hub:
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            first = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in first] == ["acknowledged"]
            first[0].ack()
            counted(hub, "ending", 1)
            publish(old, "ending", "pending")
            for delivery in outsider.fetch(10, 2000):
                delivery.ack()
            pending = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in pending] == ["pending"]
            states["ending"] = "stopped"
            assert reader.fetch(10, 2000) == []
            retired()
            assert information(hub, "ending") is None
            assert information(hub, "ending", "hub_reader_proof") is not None
            raw = cast(Any, hub)
            assert raw._loop.run(raw._js.stream_info(stream_name("ending", "EVENTS"))).state.messages == 2
        publish(old, "ending", "while-ended")
        states["ending"] = "running"
        with closing(started(signer)) as reopened:
            selected(reopened, states)
            again = reopened.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000)
            assert [delivery.event.id for delivery in again] == ["pending", "while-ended"]
            for delivery in again:
                delivery.ack()


@pytest.mark.parametrize("state", ["running", "paused", "stopping", "unknown"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_eligible_readers_keep_their_cursor_when_another_swarm_ends(signer: Any, state: str) -> None:
    states = {"kept": state, "ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "before")
        publish(old, "ending", "ending")
        with closing(started(signer)) as hub:
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            deliveries = reader.fetch(1, 2000) + reader.fetch(1, 2000)
            assert sorted(delivery.event.id for delivery in deliveries) == ["before", "ending"]
            for delivery in deliveries:
                delivery.ack()
            before = counted(hub, "kept", 1)
            states["ending"] = "drained"
            reader.fetch(10, 2000)
            retired()
            kept = information(hub, "kept")
            assert kept is not None
            assert kept.ack_floor is not None and before.ack_floor is not None
            assert kept.created == before.created
            assert kept.ack_floor.stream_seq == before.ack_floor.stream_seq == 1
        publish(old, "kept", "after")
        with closing(started(signer)) as restarted:
            selected(restarted, states)
            deliveries = restarted.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["after"]
            for delivery in deliveries:
                delivery.ack()


@pytest.mark.feature("hub-readers-running-swarms")
def test_a_position_is_read_once_the_server_counted_the_acknowledgement(
    signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    send_ack, read_information = Msg.ack, information
    parked: list[Msg] = []
    floors: list[int] = []

    async def park_ack(message: Msg) -> None:
        parked.append(message)

    def read_then_send_parked(bus: nats.NatsBus, swarm: str, durable: str | None = None) -> ConsumerInfo | None:
        info = read_information(bus, swarm, durable)
        assert info is not None and info.ack_floor is not None
        floors.append(info.ack_floor.stream_seq)
        while parked:
            cast(Any, bus)._loop.run(send_ack(parked.pop()))
        return info

    with closing(started(signer)) as hub:
        monkeypatch.setattr(Msg, "ack", park_ack)
        monkeypatch.setattr(f"{__name__}.information", read_then_send_parked)
        publish(hub, "kept", "read")
        assert received(hub.events.consumer(DURABLE, TOPIC, POLICY)) == ["read"]
        assert counted(hub, "kept", 1).num_ack_pending == 0
        assert floors[0] == 0


@pytest.mark.feature("hub-readers-running-swarms")
def test_generic_archive_access_still_reads_ended_streams(signer: Any) -> None:
    with closing(started(signer)) as old:
        publish(old, "archive", "saved")
        with closing(started(signer)) as reader:
            deliveries = reader.events.consumer("hub_reader_proof", TOPIC).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["saved"]
            deliveries[0].ack()


@pytest.mark.feature("hub-readers-running-swarms")
def test_missing_records_need_two_reads_an_hour_apart_across_hub_restarts(
    signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1_000]
    monkeypatch.setattr(nats_readers, "wall_ms", lambda: now[0])
    states = {"kept": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "active")
        publish(old, "missing", "original")
        archived = old.events.consumer(DURABLE, TOPIC, POLICY)
        first = archived.fetch(1, 2000) + archived.fetch(1, 2000)
        assert sorted(delivery.event.id for delivery in first) == ["active", "original"]
        for delivery in first:
            delivery.ack()
        counted(old, "missing", 1)
        with closing(started(signer)) as hub:
            selected(hub, states)
            hub.open_swarms(20)
            assert information(hub, "missing") is not None
            assert hub.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000) == []
        publish(old, "missing", "while-missing")
        now[0] += nats_readers.MISSING_MS - 1
        with closing(started(signer)) as hub:
            selected(hub, states)
            hub.open_swarms(20)
            assert information(hub, "missing") is not None
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            now[0] += 1
            assert reader.fetch(10, 2000) == []
            retired()
            assert information(hub, "missing") is None
            states["missing"] = "running"
            deliveries = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["while-missing"]
            deliveries[0].ack()


@pytest.mark.parametrize("unknown", ["empty", "failed"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_unknown_record_reads_remove_no_readers(signer: Any, unknown: str) -> None:
    unavailable = [False]

    def states(swarms: list[str]) -> dict[str, str | None]:
        if unavailable[0]:
            if unknown == "failed":
                raise ConnectionError("record service unavailable")
            return {}
        return dict.fromkeys(swarms, "running")

    with closing(started(signer)) as old:
        publish(old, "kept", "pending")
        with closing(started(signer)) as hub:
            hub.select_swarms(states, (DURABLE,))
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert reader.fetch(10, 2000)
            before = information(hub, "kept")
            assert before is not None
            unavailable[0] = True
            with pytest.raises((ConnectionError, RuntimeError)):
                reader.fetch(10, 2000)
            after = information(hub, "kept")
            assert after is not None
            assert after.created == before.created
            assert after.num_ack_pending == 1


@pytest.mark.feature("hub-readers-running-swarms")
def test_a_hub_that_missed_the_end_recovers_its_idle_reader_after_another_hub_retires_it(signer: Any) -> None:
    states = {"kept": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "before")
        with closing(started(signer)) as first, closing(started(signer)) as second:
            selected(first, states)
            reader = first.events.consumer(DURABLE, TOPIC, POLICY)
            for delivery in reader.fetch(10, 2000):
                delivery.ack()
            publish(old, "kept", "pending")
            assert [delivery.event.id for delivery in reader.fetch(10, 2000)] == ["pending"]
            states["kept"] = "stopped"
            selected(second, states)
            second.open_swarms(20)
            retired()
            assert information(second, "kept") is None
            states["kept"] = "running"
            again = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in again] == ["pending"]
            again[0].ack()


def read_before(old: nats.NatsBus, *swarms: str) -> None:
    """Give every swarm the hub's reader, which acknowledged one event and has a pending one."""
    for swarm in swarms:
        publish(old, swarm, f"{swarm}-read")
    reader = old.events.consumer(DURABLE, TOPIC, POLICY)
    assert sorted(received(reader) + received(reader)) == sorted(f"{swarm}-read" for swarm in swarms)
    for swarm in swarms:
        publish(old, swarm, f"{swarm}-pending")


@pytest.mark.feature("hub-retire-refused-beside-rounds")
def test_a_refused_delete_ends_no_round_and_is_told_once_and_tried_each_hour(
    signer: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    now = [1_000]
    monkeypatch.setattr(nats_readers, "wall_ms", lambda: now[0])
    states = {"running": "running", "ended": "stopped"}
    delete = f"$js.api.consumer.delete.{stream_name('ended', 'EVENTS')}.{DURABLE}".lower()
    with closing(started(signer)) as old:
        read_before(old, "running", "ended")
        with closing(signed_in(signer, deletes=False)) as hub:

            def refusals() -> int:
                retired()
                return sum(delete in text for _, text in cast(Any, hub)._refusals._seen)

            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert received(reader) == ["running-pending"]
            assert refusals() == 1
            now[0] += HOUR_MS - 1
            publish(old, "running", "same-hour")
            assert received(reader) == ["same-hour"]
            assert refusals() == 1
            now[0] += 1
            publish(old, "running", "next-hour")
            assert received(reader) == ["next-hour"]
            assert refusals() == 2
            assert information(hub, "ended") is not None
    told = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub:") and delete in line.lower()]
    assert len(told) == 1


@pytest.mark.feature("hub-retire-refused-beside-rounds")
def test_a_hub_that_may_delete_removes_the_readers_a_refused_hub_left(signer: Any) -> None:
    states = {"running": "running", "ended": "stopped"}
    with closing(started(signer)) as old:
        read_before(old, "running", "ended")
        with closing(signed_in(signer, deletes=False)) as refused:
            selected(refused, states)
            assert received(refused.events.consumer(DURABLE, TOPIC, POLICY)) == ["running-pending"]
            retired()
        with closing(signed_in(signer, deletes=True)) as hub:
            selected(hub, states)
            publish(old, "running", "with-the-right")
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert received(reader) == ["with-the-right"]
            retired()
            assert information(hub, "ended") is None
            raw = cast(Any, hub)
            assert raw._loop.run(raw._js.stream_info(stream_name("ended", "EVENTS"))).state.messages == 2
            states["ended"] = "running"
            assert received(reader) == ["ended-pending"]


@pytest.mark.feature("hub-login-removes-own-readers")
def test_the_live_hub_login_removes_its_own_reader_of_an_ended_swarm_and_no_other(signer: Any) -> None:
    own = "hub-timers"
    with closing(started(signer)) as old:
        publish(old, "ended", "ended-read")
        for durable in (own, DURABLE):
            assert received(old.events.consumer(durable, TOPIC, POLICY)) == ["ended-read"]
        with closing(signed_in(signer, deletes=False)) as hub:
            select: Callable[..., None] = cast(Any, hub).select_swarms
            select(lambda swarms: dict.fromkeys(swarms, "stopped") | {"running": "running"}, (own, DURABLE))
            hub.open_swarms(20)
            retired()
            assert information(hub, "ended", own) is None
            assert information(hub, "ended", DURABLE) is not None
            raw = cast(Any, hub)
            with pytest.raises(Exception, match="(?i)permissions violation|timeout"):
                raw._loop.run(raw._js.delete_stream(stream_name("ended", "EVENTS")))
            assert raw._loop.run(raw._js.stream_info(stream_name("ended", "EVENTS"))).state.messages == 1


@pytest.mark.feature("hub-retire-refused-beside-rounds")
def test_a_delete_in_flight_holds_no_round_and_a_swarm_reopened_meanwhile_loses_no_event(
    signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = {"running": "running", "first": "stopped", "second": "stopped"}
    entered, release = threading.Event(), threading.Event()
    asked: list[str] = []
    with closing(started(signer)) as old:
        read_before(old, "running", "first", "second")
        with closing(signed_in(signer, deletes=True)) as hub:
            raw = cast(Any, hub)
            delete = raw._js.delete_consumer

            async def held(stream: str, name: str) -> bool:
                asked.append(stream)
                entered.set()
                await asyncio.to_thread(release.wait, 25)
                return await delete(stream, name)

            monkeypatch.setattr(raw._js, "delete_consumer", held)
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            try:
                assert received(reader) == ["running-pending"]
                assert entered.wait(10)
                states["first"] = "running"
                publish(old, "running", "beside")
                assert received(reader) == ["beside"]
                assert asked == [stream_name("first", "EVENTS")]
            finally:
                release.set()
            retired()
            assert received(reader) == ["first-pending"]
            assert information(hub, "first") is not None
            assert information(hub, "second") is None
