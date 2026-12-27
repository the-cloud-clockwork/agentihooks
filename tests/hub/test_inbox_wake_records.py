from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import deadlines
from scripts.events.envelope import Envelope
from scripts.hub.inbox_wake import InboxWake
from scripts.inbox.store import InboxStore
from tests.hub.test_inbox_wake import W, advance, pump, send
from tests.hub.test_inbox_wake import rig as rig

pytestmark = [pytest.mark.unit, pytest.mark.feature("inbox-wake-record-ends")]


def _record(rig: SimpleNamespace, item_id: str) -> Any:
    return rig.reactor.state.get(rig.reactor._key("sw", item_id))


@pytest.fixture(autouse=True)
def route_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.swarm.naming.NameRegistry.slug_of", lambda self, address: "sw")


@pytest.mark.feature("inbox-wake-record-ends")
def test_type_diagnostics() -> None:
    import json
    from pathlib import Path

    from scripts import type_gate

    found: dict[str, list[dict[str, Any]]] = {}
    files = [
        "scripts/feature_checks/inbox_wake_records.py",
        "scripts/hub/inbox_wake_store.py",
        "tests/events/test_inbox_wake_store.py",
    ]
    type_gate.measure(Path(__file__).resolve().parents[2], files, found)
    print(json.dumps(found, sort_keys=True))
    assert not any(found.values())


@pytest.mark.parametrize("finish", ["done", "cancel", "withdraw"])
@pytest.mark.feature("inbox-wake-record-ends")
def test_closed_message_leaves_no_wake_record(rig: SimpleNamespace, finish: str) -> None:
    item, _ = send(rig)
    other, _ = send(rig)
    assert _record(rig, item.id) is not None
    if finish == "withdraw":
        rig.inbox.withdraw(item.id, "swarm", "agent ended")
    else:
        rig.inbox.close(item.id, "worker", finish, "handled")
    rig.reactor.flush()
    assert _record(rig, item.id) is None
    assert _record(rig, other.id) is not None


@pytest.mark.feature("inbox-wake-record-ends")
def test_closed_late_arrival_and_expiry_stay_gone_after_restart(rig: SimpleNamespace) -> None:
    item, _ = send(rig)
    [arrival] = rig.bus.events.consumer("late-closed", "swarm.*.inbox-wake.requested").fetch(10, 0)
    expiry = deadlines.expired(Envelope.decode(_record(rig, item.id).value))
    rig.inbox.close(item.id, "worker", "done", "handled")
    rig.reactor.flush()
    rig.reactor = InboxWake(rig.bus, store=rig.store, ledger=rig.ledger, herdr=rig.herdr, clock=lambda: rig.clock.now)
    rig.reactor.handle(arrival.event)
    rig.reactor.handle(expiry)
    advance(rig, 1000 + W)
    assert _record(rig, item.id) is None
    assert rig.herdr.prompts == []
    assert rig.ledger.alerts == [] and rig.ledger.followups == []


@pytest.mark.feature("inbox-wake-record-ends")
def test_message_closed_before_its_first_arrival_creates_no_record(rig: SimpleNamespace) -> None:
    item = rig.inbox.send("sender", "worker", "request")
    rig.inbox.close(item.id, "worker", "done", "handled")
    rig.reactor.handle(Envelope("late", "inbox.wake", "sw", "inbox-wake", item.id, 1, 1000, "sender", {}))
    assert _record(rig, item.id) is None


@pytest.mark.feature("inbox-wake-record-ends")
def test_missing_message_ends_its_record_at_expiry(rig: SimpleNamespace) -> None:
    item, _ = send(rig)
    rig.inbox.redis.delete(rig.inbox.key("item", item.id))
    advance(rig, 1000)
    assert _record(rig, item.id) is None
    assert rig.herdr.prompts == []


@pytest.mark.feature("inbox-wake-record-ends")
def test_open_copy_in_another_world_keeps_the_wake_record(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import scope

    item, _ = send(rig)
    monkeypatch.setattr(scope, "member", lambda: "hive")
    copy = InboxStore(rig.inbox.redis, world="hive")
    copy.send("sender", "worker", item.text, item_id=item.id)
    monkeypatch.setattr(scope, "member", lambda: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    rig.inbox.close(item.id, "worker", "done", "handled")
    rig.reactor.flush()
    assert _record(rig, item.id) is not None
    copy.close(item.id, "worker", "done", "handled")
    rig.reactor.flush()
    assert _record(rig, item.id) is None


@pytest.mark.feature("inbox-wake-record-ends")
def test_failed_cancellation_keeps_record_and_note_for_retry(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    item, _ = send(rig)
    rig.inbox.close(item.id, "worker", "done", "handled")
    publish = rig.bus.events.publish

    def refused(subject: str, event: Envelope) -> Any:
        if event.type == "deadline.cancelled":
            raise RuntimeError("publication unavailable")
        return publish(subject, event)

    monkeypatch.setattr(rig.bus.events, "publish", refused)
    rig.reactor.flush()
    assert _record(rig, item.id) is not None
    assert rig.inbox.closed_names(rig.clock.now + 3_600_000, 32)
    monkeypatch.setattr(rig.bus.events, "publish", publish)
    rig.clock.now += 3_600_000
    rig.reactor.flush()
    assert _record(rig, item.id) is None
    assert rig.inbox.closed_names(rig.clock.now, 32) == []


@pytest.mark.feature("inbox-wake-record-ends")
def test_lease_guard_keeps_closed_wake_record(rig: SimpleNamespace) -> None:
    item, _ = send(rig)
    rig.inbox.close(item.id, "worker", "done", "handled")
    rig.reactor.flush(lambda: False)
    assert _record(rig, item.id) is not None
    rig.reactor.flush()
    assert _record(rig, item.id) is None


@pytest.mark.feature("inbox-wake-record-ends")
def test_legacy_record_without_close_note_is_swept_and_open_one_stays(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    item, _ = send(rig)
    other, _ = send(rig)
    rig.inbox.close(item.id, "worker", "done", "handled")
    for item_id, address in rig.inbox.closed_names(rig.clock.now, 32):
        rig.inbox.drop_note(item_id, address)
    rows = [_record(rig, item.id), _record(rig, other.id)]
    monkeypatch.setattr(rig.reactor.records, "page", lambda limit: rows)
    rig.reactor.flush()
    assert _record(rig, item.id) is None
    assert _record(rig, other.id) is not None


@pytest.mark.feature("inbox-wake-record-ends")
def test_open_wake_survives_restart_and_redelivery(rig: SimpleNamespace) -> None:
    item, _ = send(rig)
    advance(rig, 1000)
    rig.inbox.deliver(item.id, "worker")
    rig.reactor = InboxWake(rig.bus, store=rig.store, ledger=rig.ledger, herdr=rig.herdr, clock=lambda: rig.clock.now)
    advance(rig, 1000 + W)
    assert _record(rig, item.id) is not None
    advance(rig, 1000 + 2 * W)
    pump(rig)
    assert _record(rig, item.id) is not None
    assert len(rig.herdr.prompts) >= 1
