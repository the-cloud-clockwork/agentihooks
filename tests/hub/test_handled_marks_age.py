import asyncio
import json
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from nats.js import JetStreamContext
from nats.js.api import StreamConfig

from scripts.events import memory, nats
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name, subject
from scripts.hub import pulls, runner
from scripts.hub.registry import Reactor, Registry
from tests.events import nats_server

MARKS = "KV_hub-versions"
AGE = 45 * 24 * 3600.0


@dataclass
class Page:
    streams: list[Any]
    total: int

    def __iter__(self) -> Any:
        return iter(self.streams)


def server() -> Any:
    configs = [
        StreamConfig(name=nats.EVENT_STREAM, max_age=14 * 24 * 3600.0),
        StreamConfig(name=stream_name("running", "EVENTS"), max_age=14 * 24 * 3600.0),
        StreamConfig(name=legacy_stream_name("ended", "EVENTS"), max_age=14 * 24 * 3600.0),
        StreamConfig(name=stream_name("running", "DEAD"), max_age=None),
    ]
    rows = [SimpleNamespace(config=config) for config in configs]
    store = StreamConfig(name=MARKS, subjects=["$KV.hub-versions.>"], max_msgs_per_subject=1, max_bytes=-1)
    return SimpleNamespace(
        rows=rows,
        streams_info_iterator=AsyncMock(side_effect=[Page(rows[:2], 4), Page(rows[2:], 4)]),
        stream_info=AsyncMock(return_value=SimpleNamespace(config=store)),
        update_stream=AsyncMock(),
        get_msg=AsyncMock(side_effect=AssertionError("no handled key reads")),
    )


@pytest.mark.feature("handled-marks-age")
def test_complete_inventory_updates_only_marks_age_once_and_none_lifts_it() -> None:
    js = server()
    before = js.stream_info.return_value.config
    assert asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), AGE)) == {}
    js.update_stream.assert_awaited_once_with(config=replace(before, max_age=AGE))
    assert [call.kwargs["offset"] for call in js.streams_info_iterator.await_args_list] == [0, 2]
    js.stream_info.return_value.config = replace(before, max_age=AGE)
    js.streams_info_iterator.side_effect = [Page(js.rows, 4)]
    assert asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), AGE)) == {}
    js.update_stream.assert_awaited_once()
    js.streams_info_iterator.side_effect = AssertionError("rollback needs no event inventory")
    assert asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), None)) == {}
    assert js.update_stream.await_args.kwargs["config"] == replace(before, max_age=None)
    js.get_msg.assert_not_awaited()
    assert "max_age" not in nats.STATE_LIMITS["hub-versions"]


@pytest.mark.feature("handled-marks-age")
@pytest.mark.parametrize("age", [None, 0.0, AGE / 2, AGE, -1.0, float("nan"), float("inf")])
def test_one_unsafe_events_stream_keeps_the_store_unchanged_and_is_named(age: float | None) -> None:
    js = server()
    js.rows[2].config = replace(js.rows[2].config, max_age=age)
    failed = asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), AGE))
    assert list(failed) == [js.rows[2].config.name]
    js.update_stream.assert_not_awaited()


@pytest.mark.feature("handled-marks-age")
@pytest.mark.parametrize("failure", ["error", "empty", "no-events", "no-shared"])
def test_incomplete_or_failed_inventory_never_changes_marks(failure: str) -> None:
    js = server()
    if failure == "error":
        js.streams_info_iterator.side_effect = [Page(js.rows[:2], 4), ConnectionError("lost page")]
    elif failure == "empty":
        js.streams_info_iterator.side_effect = [Page(js.rows[:2], 4), Page([], 4)]
    elif failure == "no-events":
        js.streams_info_iterator.side_effect = [Page([], 0)]
    else:
        js.streams_info_iterator.side_effect = [Page(js.rows[1:], 3)]
    failed = asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), AGE))
    assert failed
    js.update_stream.assert_not_awaited()


@pytest.mark.feature("handled-marks-age")
def test_store_settings_failure_is_reported_without_rebuilding_the_store() -> None:
    js = server()
    js.update_stream.side_effect = RuntimeError("refused")
    failed = asyncio.run(nats.reconcile_marks_age(cast(JetStreamContext, js), AGE))
    assert "refused" in failed[MARKS]
    js.update_stream.assert_awaited_once()


def event(ident: str, at: int) -> Envelope:
    return Envelope(ident, "wake.requested", "crew", "wake", "one", 1, at, "test", {})


@pytest.mark.feature("handled-marks-age")
def test_runner_reconciles_before_detached_work_once(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = memory.open_bus(BusConfig(), clock=lambda: 100_000)
    trace: list[str] = []
    monkeypatch.setattr(bus, "reconcile_marks_age", lambda: trace.append("age"), raising=False)
    monkeypatch.setattr(
        bus,
        "marks_age_status",
        lambda: {"age_s": AGE, "messages": 2, "oldest": "2026-12-30T00:00:00Z"},
        raising=False,
    )
    hub = runner.HubRunner(cast(Any, bus), Registry([]), "a", clock=lambda: 100_000)
    monkeypatch.setattr(hub, "_start_detached", lambda *_: trace.append("work"))
    hub.run_once(timeout_ms=0)
    hub.run_once(timeout_ms=0)
    assert trace == ["age", "work", "work"]


@pytest.mark.feature("handled-marks-age")
@pytest.mark.parametrize("age,at,outcome", [(1.0, 98_999, "skipped"), (1.0, 99_000, "handled"), (None, 0, "handled")])
def test_expired_republished_wake_without_a_mark_never_wakes_twice(
    monkeypatch: pytest.MonkeyPatch, age: float | None, at: int, outcome: str
) -> None:
    monkeypatch.setattr(runner, "EVENTS_MAX_AGE_S", age, raising=False)
    bus = memory.open_bus(BusConfig(), clock=lambda: 100_000)
    woke = Mock()
    reactor = Reactor("wake", "swarm.>", woke)
    hub = runner.HubRunner(cast(Any, bus), Registry([reactor]), "a", clock=lambda: 100_000)
    monkeypatch.setattr(bus, "reconcile_marks_age", lambda: {}, raising=False)
    delivery = Mock(event=event("republished", at))
    assert hub._deliver(reactor, delivery) == outcome
    delivery.ack.assert_called_once()
    assert woke.call_count == int(outcome == "handled")
    if outcome == "skipped":
        assert bus.state(runner.VERSIONS).get(runner.handled_key(reactor, delivery.event)) is None


@pytest.mark.feature("handled-marks-age")
def test_recent_republished_event_keeps_its_handled_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "EVENTS_MAX_AGE_S", 1.0, raising=False)
    bus = memory.open_bus(BusConfig(), clock=lambda: 100_000)
    woke = Mock()
    reactor = Reactor("wake", "swarm.>", woke)
    hub = runner.HubRunner(cast(Any, bus), Registry([reactor]), "a", clock=lambda: 100_000)
    assert hub._deliver(reactor, Mock(event=event("first", 99_999))) == "handled"
    assert hub._deliver(reactor, Mock(event=event("again", 99_999))) == "skipped"
    woke.assert_called_once()


@pytest.mark.feature("handled-marks-age")
def test_a_backend_without_mark_expiry_keeps_its_unlimited_event_age(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "EVENTS_MAX_AGE_S", 1.0)
    bus = memory.open_bus(BusConfig(), clock=lambda: 100_000)
    woke = Mock()
    reactor = Reactor("wake", "swarm.>", woke)
    hub = runner.HubRunner(cast(Any, bus), Registry([reactor]), "a", clock=lambda: 100_000)
    assert hub._deliver(reactor, Mock(event=event("unlimited", 0))) == "handled"
    woke.assert_called_once()


@pytest.mark.feature("handled-marks-age")
@pytest.mark.parametrize("age,at,published", [(100.0, 899_999, False), (100.0, 900_000, True), (None, 0, True)])
def test_pending_poll_discards_only_expired_rows_and_preserves_concurrent_additions(
    monkeypatch: pytest.MonkeyPatch, age: float | None, at: int, published: bool
) -> None:
    monkeypatch.setattr(pulls, "EVENTS_MAX_AGE_S", age, raising=False)
    bus = memory.open_bus(BusConfig())
    url = "https://github.com/acme/repo/pull/1"
    hub = pulls.Pulls(cast(Any, bus), fetch=lambda _: pulls.Observation(url), clock=lambda: 1_000_000)
    hub.track("crew", url)
    store = bus.state(pulls.BUCKET)
    entry = store.get(pulls.key(url))
    assert entry is not None
    row = {"subject": subject("crew", "wake", "requested"), "event": event("old", at).to_dict()}
    concurrent = {"subject": row["subject"], "event": event("concurrent", 999_999).to_dict()}
    store.update(pulls.key(url), json.dumps({**json.loads(entry.value), "pending": [row]}).encode(), entry.revision)
    original = hub._snapshot
    added = False

    def snapshot(link: str) -> dict[str, Any] | None:
        nonlocal added
        seen = original(link)
        if added:
            return seen
        added = True
        current = store.get(pulls.key(link))
        assert current is not None
        value = json.loads(current.value)
        store.update(pulls.key(link), json.dumps({**value, "pending": [row, concurrent]}).encode(), current.revision)
        return seen

    monkeypatch.setattr(hub, "_snapshot", snapshot)
    publish = Mock(return_value=True)
    monkeypatch.setattr(bus.events, "publish", publish)
    hub.poll()
    assert publish.call_count == int(published)
    final = original(url)
    assert final is not None and final["pending"] == [concurrent]


@pytest.mark.feature("handled-marks-age")
def test_real_store_keeps_rows_and_lasting_positions_and_prior_opener_keeps_age(tmp_path: Path) -> None:
    with nats_server.running(tmp_path / "jetstream") as url:
        config = BusConfig(backend="nats", url=url, scoped=True)
        bus = nats.open_bus(config)
        try:
            marks = bus.state("hub-versions")
            leases = bus.state("hub-leases")
            marks.create("kept", b"7")
            leases.create("reader-position.probe", b"23")
            view = bus.for_swarm("crew")
            view.events.consumer("marks-age-reader", "swarm.>")
            assert bus.reconcile_marks_age() == {}
            assert bus._loop.run(bus._js.stream_info(MARKS)).config.max_age == AGE
            kept = marks.get("kept")
            assert kept is not None and kept.value == b"7"
        finally:
            bus.close()
        bus = nats.open_bus(config)
        try:
            assert bus._loop.run(bus._js.stream_info(MARKS)).config.max_age == AGE
            kept = bus.state("hub-versions").get("kept")
            position = bus.state("hub-leases").get("reader-position.probe")
            assert kept is not None and kept.value == b"7"
            assert position is not None and position.value == b"23"
            assert bus.for_swarm("crew").events.consumer("marks-age-reader", "swarm.>") is not None
            assert bus.reconcile_marks_age(None) == {}
            assert not bus._loop.run(bus._js.stream_info(MARKS)).config.max_age
        finally:
            bus.close()


@pytest.mark.feature("handled-marks-age")
def test_after_physical_mark_expiry_an_old_wake_cannot_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "EVENTS_MAX_AGE_S", 0.2, raising=False)
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url, dedupe_window_ms=100))
        try:
            marks = bus.state("hub-versions")
            leases = bus.state("hub-leases")
            leases.create("reader-position.probe", b"23")
            settings = bus._loop.run(bus._js.stream_info(MARKS)).config
            bus._loop.run(bus._js.update_stream(config=replace(settings, duplicate_window=0.1)))
            assert bus.reconcile_event_age(0.2) == {}
            reconcile = bus.reconcile_marks_age
            monkeypatch.setattr(bus, "reconcile_marks_age", lambda: reconcile(0.6))
            woke = Mock()
            reactor = Reactor("wake", "swarm.>", woke)
            hub = runner.HubRunner(cast(Any, bus), Registry([reactor]), "a", detach=False)
            original = event("original-wake", int(time.time() * 1000))
            topic = subject("crew", "wake", "requested")
            assert bus.events.publish(topic, original)
            assert hub.run_once(timeout_ms=1000)["wake"] == ["handled"]
            key = runner.handled_key(reactor, original)
            until = time.monotonic() + 5.0
            while marks.get(key) is not None:
                assert time.monotonic() < until
                time.sleep(0.02)
            assert bus.events.publish(topic, original)
            assert hub.run_once(timeout_ms=1000)["wake"] == ["skipped"]
            woke.assert_called_once()
            position = leases.get("reader-position.probe")
            assert position is not None and position.value == b"23"
            assert bus._loop.run(bus._js.stream_info(nats.EVENT_STREAM)).config.max_age == 0.2
        finally:
            bus.close()


@pytest.mark.feature("handled-marks-age")
def test_metadata_receipt_uses_one_stream_info_request_and_no_key_walk() -> None:
    bus = cast(Any, object.__new__(nats.NatsBus))
    bus._config = BusConfig()
    api = AsyncMock(
        return_value={
            "config": {"max_age": 45 * 24 * 3600 * 1_000_000_000},
            "state": {"messages": 17, "first_ts": "2026-12-30T00:00:00Z"},
        }
    )
    bus._js = SimpleNamespace(_api_request=api)
    bus._loop = SimpleNamespace(run=asyncio.run)
    assert bus.marks_age_status() == {"age_s": AGE, "messages": 17, "oldest": "2026-12-30T00:00:00Z"}
    api.assert_awaited_once()
    assert api.await_args is not None
    assert api.await_args.args[0].endswith(".STREAM.INFO.KV_hub-versions")
