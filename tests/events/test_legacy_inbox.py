import json
import secrets
from hashlib import sha256
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, nats_batch, nats_payload
from scripts.events.config import BACKEND_ENV, BIND_ENV, CREDENTIALS_ENV, SCOPED_ENV, URL_ENV
from scripts.events.envelope import Envelope
from scripts.events.nats_state import LegacyStateUnowned
from scripts.events.subjects import stream_name
from scripts.swarm import controller
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import review
from tests.events.test_nats_migration import buses as buses
from tests.hive.test_nats_grant import signer as signer
from tests.store_double import StoreDouble
from tests.swarm.test_delivery import FakeHerdr
from tests.swarm.test_tick import FakeLedger, FakeRuntime

pytestmark = pytest.mark.unit

Buses = tuple[nats.NatsBus, nats.NatsBus]
REFUSAL = "legacy state requires explicit key ownership: swarm 'rig' bucket 'inbox'"


def _hash(*parts: str) -> str:
    return sha256(json.dumps(parts).encode()).hexdigest()


def _message(legacy: nats.NatsBus, swarm: str, item: str, text: str = "hello") -> str:
    """One message of a swarm and its delivery record, as the inbox wrote them to the bucket every swarm shared."""
    address = f"eng-1@{swarm}"
    event = Envelope(item, "inbox.sent", swarm, "inbox", address, 1, 0, "master", {"id": item, "text": text})
    old = legacy.state("inbox")
    send = f"send.{_hash(item)}"
    old.create(send, event.encode())
    old.create(f"delivery.{_hash(swarm, address, item)}", b'{"confirmed": true}')
    return send


def _held(legacy: nats.NatsBus) -> dict[str, int]:
    info: Any = legacy._loop.run(legacy._js.stream_info("KV_inbox", subjects_filter=">"))
    return info.state.subjects


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_new_swarm_gets_an_empty_inbox_while_the_shared_bucket_holds_entries_of_others(buses: Buses) -> None:
    legacy, hub = buses
    send = _message(legacy, "other", "m1")
    before = _held(legacy)

    state = hub.for_swarm("rig").state("inbox")

    assert state.get(send) is None
    assert state.create("send.own", b"mine")
    assert _held(legacy) == before


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_swarm_with_a_message_in_the_shared_bucket_is_refused_and_nothing_is_moved(buses: Buses) -> None:
    legacy, hub = buses
    _message(legacy, "other", "m1")
    _message(legacy, "rig", "m2")
    before = _held(legacy)

    with pytest.raises(LegacyStateUnowned) as caught:
        hub.for_swarm("rig")

    assert str(caught.value) == REFUSAL
    assert _held(legacy) == before


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_message_stored_in_pages_still_names_its_owner(buses: Buses) -> None:
    legacy, hub = buses
    _message(legacy, "rig", "m1", secrets.token_hex(1_200_000))
    assert any("._chunks." in name for name in _held(legacy))

    with pytest.raises(LegacyStateUnowned):
        hub.for_swarm("rig")
    assert hub.for_swarm("new").state("inbox").get("send.any") is None


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_deleted_message_owns_nothing(buses: Buses) -> None:
    legacy, hub = buses
    send = _message(legacy, "rig", "m1")
    entry = legacy.state("inbox").get(send)
    assert entry is not None
    legacy.state("inbox").delete(send, entry.revision)

    assert hub.for_swarm("rig").state("inbox").get(send) is None


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_delivery_record_whose_message_was_purged_refuses_no_swarm(buses: Buses) -> None:
    legacy, hub = buses
    send = _message(legacy, "other", "m1")
    legacy._loop.run(legacy._js.purge_stream("KV_inbox", subject=f"$KV.inbox.{send}"))

    assert hub.for_swarm("rig").state("inbox").get(send) is None


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("send.unreadable", b"retained"),
        ("send.broken-pages", nats_payload.PAGED + b'["token", "x"]'),
        ("unknown-owner", b"retained"),
        ("delivery.short", b"retained"),
    ],
)
def test_an_entry_whose_owner_cannot_be_told_refuses_every_swarm(buses: Buses, key: str, value: bytes) -> None:
    legacy, hub = buses
    _message(legacy, "other", "m1")
    legacy._loop.run(legacy._js.publish(f"$KV.inbox.{key}", value))

    with pytest.raises(LegacyStateUnowned) as caught:
        hub.for_swarm("rig")
    assert str(caught.value) == REFUSAL


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_failed_read_of_the_shared_bucket_refuses_and_the_next_call_reads_again(
    buses: Buses, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy, hub = buses
    _message(legacy, "other", "m1")

    async def silent(*args: Any, **kwargs: Any) -> None:
        raise BusTimeout

    with monkeypatch.context() as broken:
        broken.setattr(nats_batch, "last_per_subject", silent)
        with pytest.raises(LegacyStateUnowned) as caught:
            hub.for_swarm("rig")
    assert str(caught.value) == REFUSAL
    assert hub.for_swarm("rig").state("inbox").get("send.any") is None


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_refused_swarm_costs_one_read_until_the_shared_bucket_changes(
    buses: Buses, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy, hub = buses
    _message(legacy, "rig", "m1")
    read, reads = nats_batch.last_per_subject, []

    async def counted(js: Any, stream: str, *args: Any, **kwargs: Any) -> Any:
        reads.append(stream)
        return await read(js, stream, *args, **kwargs)

    monkeypatch.setattr(nats_batch, "last_per_subject", counted)
    for _ in range(3):
        with pytest.raises(LegacyStateUnowned):
            hub.for_swarm("rig")
    assert reads == ["KV_inbox"]

    _message(legacy, "other", "m2")
    with pytest.raises(LegacyStateUnowned):
        hub.for_swarm("rig")
    assert reads == ["KV_inbox"] * 2


def _forget_review_buses() -> None:
    """Close and drop the buses the review step keeps for the process, which else reach the next test."""
    for cached in (review._bus, review._hub_bus):
        bus = cached() if cached.cache_info().currsize else None
        cached.cache_clear()
        if bus is not None:
            bus.close()


def _round(hub: nats.NatsBus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    """Run one controller round of the new swarm sw, with one agent, on the real server; how each step ended."""
    credentials = hub._config.credentials
    assert credentials is not None
    settings = {BACKEND_ENV: "nats", URL_ENV: hub._config.url or "", CREDENTIALS_ENV: credentials, SCOPED_ENV: "1"}
    for name, value in {**settings, "AGENTIHOOKS_DEPLOYMENT": "distributed"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(BIND_ENV, raising=False)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", ".", 1, 0, state="running"))
    store.put_agent("sw", AgentRecord("engineer@a1b2c3-0001", "eng", "t1"))
    ledger, runtime = FakeLedger([{"id": "t1", "lane": "eng", "state": "open"}]), FakeRuntime()
    runtime.live.add("engineer@a1b2c3-0001")
    capsys.readouterr()

    try:
        assert list(controller.run_once(store, ledger=ledger, runtime=runtime, messenger=FakeHerdr({}))) == ["sw"]
    finally:
        _forget_review_buses()

    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith('{"event": "swarm_tick_step",')]
    ended = [row for row in map(json.loads, lines) if row["phase"] == "finished"]
    return {row["step"]: row.get("error", row["outcome"]) for row in ended}


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_controller_round_of_a_new_swarm_makes_its_inbox_and_meets_no_refusal(
    buses: Buses, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy, hub = buses
    send = _message(legacy, "other", "m1")
    before = _held(legacy)

    steps = _round(hub, monkeypatch, capsys)

    assert steps["reap"] == "success"
    assert not [step for step, end in steps.items() if end.endswith(LegacyStateUnowned.__name__)]
    assert hub._loop.run(hub._js.stream_info(stream_name("sw", "STATE_inbox")))
    assert hub.for_swarm("sw").state("inbox").get(send) is None
    assert _held(legacy) == before


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_a_controller_round_of_a_swarm_with_a_message_in_the_shared_bucket_meets_the_refusal(
    buses: Buses, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy, hub = buses
    _message(legacy, "sw", "m1")

    assert _round(hub, monkeypatch, capsys)["reap"].endswith(LegacyStateUnowned.__name__)
