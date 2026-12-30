from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import registry as hive_registry
from scripts.hub import preemption, registry
from scripts.inbox.store import InboxStore
from scripts.swarm import preempt
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"


def rows():
    return {
        "t1": {"id": "t1", "lane": "eng", "rank": "high", "state": "claimed", "claimed_by": "e1"},
        "t2": {"id": "t2", "lane": "eng", "state": "claimed", "claimed_by": "e2"},
        "t3": {"id": "t3", "lane": "eng", "rank": "urgent", "state": "open", "claimed_by": ""},
    }


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1, engine="events"))
    hive_registry.register(store.redis, "hive-a", "hive-a", ["/repo"])
    hive_registry.beat(store.redis, "hive-a", {"heartbeat_at": preempt.ANSWER_MS})
    for name, task in (("e1", "t1"), ("e2", "t2")):
        store.put_agent(SLUG, AgentRecord(name, "eng", task, started_at=0))
        store.claim(SLUG, task, name, 60_000)
    found = rows()
    ledger = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {SLUG: {"tasks": list(found.values()), "phases": [], "freezes": []}}[slug],
    )
    now = SimpleNamespace(ms=1_000)
    from scripts.hive.orders import Orders
    from tests.hub.test_preemption_placement import work_answer

    monkeypatch.setattr(Orders, "command", lambda orders, hive, order: work_answer(order, now.ms))
    reactor = preemption.Preemption(store, ledger, clock=lambda: now.ms)
    yield SimpleNamespace(store=store, reactor=reactor, now=now)
    store.redis.close()


def asks(store, name):
    return [item for item in InboxStore(store.redis).open_items(name) if item.ref.startswith(f"{preempt.REF}:")]


def poll_at(rig, *times):
    for at in times:
        rig.now.ms = at
        rig.reactor.poll()


def test_the_hub_registers_preemption_as_a_singleton_poll():
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus

    def clock():
        return 5

    bus = open_bus(BusConfig())
    try:
        found = {reactor.name: reactor for reactor in registry.configured(bus, clock)}
    finally:
        bus.close()
    reactor = found["preemption"]
    assert reactor.singleton and reactor.poll.__self__._clock is clock
    assert reactor.subject == "swarm.*.preemption.requested"
    assert reactor.handler(None) is None


def test_a_hub_without_a_ledger_reads_through_a_service_ledger_client(rig, monkeypatch):
    made = []
    monkeypatch.setattr(preemption, "LedgerClient", lambda **kwargs: made.append(kwargs) or rig.reactor._ledger)
    reactor = preemption.Preemption(rig.store, clock=lambda: 1_000)
    reactor.poll()
    assert made == [{"service": True}]


def test_a_hub_started_at_time_zero_preempts_one_interval_later(rig):
    poll_at(rig, 0, preemption.INTERVAL_MS)
    assert len(asks(rig.store, "e2")) == 1


def test_an_urgent_task_still_waiting_a_tick_later_asks_the_lowest_holder_and_logs_it(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    poll_at(rig, 1_000)
    assert asks(rig.store, "e1") == asks(rig.store, "e2") == []
    poll_at(rig, 1_000 + preemption.INTERVAL_MS)
    sent = asks(rig.store, "e2")
    assert len(sent) == 1 and asks(rig.store, "e1") == []
    assert sent[0].task == "t2" and sent[0].sender == preempt.SENDER
    assert sent[0].ref == f"{preempt.REF}:t3:{1_000 + preemption.INTERVAL_MS}"
    assert sent[0].text == preempt.TEXT.format(slug=SLUG, waiting="t3", lane="eng", task="t2")
    line = f"hub: preemption swarm={SLUG}: asked e2 to hand off task t2 for urgent task t3 as message {sent[0].id}"
    assert [entry.split(" decision=", 1)[0] for entry in capsys.readouterr().err.splitlines()] == [line]
    poll_at(rig, 1_000 + 2 * preemption.INTERVAL_MS)
    assert asks(rig.store, "e2") == sent
    assert capsys.readouterr().err == ""


@pytest.mark.feature("swarm-preempt-decision-snapshot")
def test_hub_logs_the_selected_snapshot_after_send(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    found = rows()
    document = {"tasks": list(found.values()), "phases": [], "freezes": [{"verb": "focus", "target": "lane:eng"}]}
    rig.store.update(SLUG, max_ci=2, max_plan=0, max_review=0)
    poll_at(rig, 1_000)
    assert capsys.readouterr().err == ""
    ledger = rig.reactor._source
    monkeypatch.setattr(ledger, "state", lambda slug: document)
    original = InboxStore.send

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Decision state was read after send")

    def send(inbox: InboxStore, *args: Any, **kwargs: Any) -> Any:
        found["t2"]["rank"] = "urgent"
        found["t3"]["rank"] = "low"
        document["freezes"].clear()
        rig.store.update(SLUG, max_eng=99)
        monkeypatch.setattr(ledger, "state", forbidden)
        monkeypatch.setattr(rig.store, "config", forbidden)
        monkeypatch.setattr(rig.store, "agents", forbidden)
        return original(inbox, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    poll_at(rig, 1_000 + preemption.INTERVAL_MS)
    sent = asks(rig.store, "e2")
    assert len(sent) == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    prefix, separator, payload = lines[0].partition(" decision=")
    assert (
        prefix
        == f"hub: preemption swarm={SLUG}: asked e2 to hand off task t2 for urgent task t3 as message {sent[0].id}"
    )
    assert separator == " decision="
    assert payload == (
        '{"holder_focused":true,"holder_rank":null,"lanes":{"ci":{"cap":2,"held":0},'
        '"eng":{"cap":2,"held":2},"plan":{"cap":0,"held":0},"review":{"cap":0,"held":0}},'
        '"waiting_rank":"urgent"}'
    )


def test_polls_inside_one_tick_interval_run_preemption_once(rig):
    poll_at(rig, 1_000, 2_000, preemption.INTERVAL_MS)
    assert asks(rig.store, "e2") == []
    poll_at(rig, 1_000 + preemption.INTERVAL_MS)
    assert len(asks(rig.store, "e2")) == 1


@pytest.mark.feature("swarm-preempt-claim-view-once-per-pass")
def test_the_hub_preempts_with_the_tick_claim_view_builder(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import tick

    seen: list[preempt.Seats] = []
    monkeypatch.setattr(preempt, "run", lambda *args: seen.append(args[-1]) or [])
    poll_at(rig, 1_000)
    assert [seats.view for seats in seen] == [tick.claim_view]


def test_a_paused_swarm_asks_nobody(rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    rig.store.update(SLUG, state="paused")
    poll_at(rig, 1_000, 1_000 + preemption.INTERVAL_MS)
    assert asks(rig.store, "e1") == asks(rig.store, "e2") == []
    assert capsys.readouterr().err == ""


def test_a_pass_stopped_by_a_lost_lease_runs_on_the_next_poll(rig):
    for at in (1_000, 1_000 + preemption.INTERVAL_MS):
        rig.now.ms = at
        rig.reactor.poll(lambda: False)
    assert asks(rig.store, "e2") == []
    poll_at(rig, 1_000 + preemption.INTERVAL_MS, 1_000 + 2 * preemption.INTERVAL_MS)
    assert len(asks(rig.store, "e2")) == 1


def test_an_unanswered_ask_passes_to_the_next_holder_after_the_answer_window(rig):
    asked_at = 1_000 + preemption.INTERVAL_MS
    poll_at(rig, 1_000, asked_at, asked_at + preemption.INTERVAL_MS)
    assert asks(rig.store, "e1") == []
    poll_at(rig, asked_at + preempt.ANSWER_MS)
    assert len(asks(rig.store, "e1")) == 1 and len(asks(rig.store, "e2")) == 1


def test_an_urgent_task_a_hive_refused_to_place_asks_nobody(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import placement_waits

    placement_waits.observe(rig.store, SLUG, "eng", "t3", "no eng hive has room: cpu", 1_000)
    poll_at(rig, 1_000, 1_000 + preemption.INTERVAL_MS, 1_000 + 2 * preemption.INTERVAL_MS)
    assert asks(rig.store, "e1") == asks(rig.store, "e2") == []
    assert capsys.readouterr().err == ""


def test_a_refused_ledger_write_skips_the_swarm_and_keeps_the_interval(rig, monkeypatch, capsys):
    from scripts.swarm.ledger_client import LedgerRefused

    def refused(*args):
        raise LedgerRefused("busy")

    monkeypatch.setattr(preempt, "run", refused)
    poll_at(rig, 1_000, 2_000)
    name = f"{refused.__module__}.{refused.__qualname__}"
    assert capsys.readouterr().err.splitlines() == [
        f"{name} skipped, the ledger refused its write: busy",
        f"hub: preemption swarm={SLUG}: skipped {name}: the ledger refused its write",
    ]


def test_a_failing_swarm_leaves_the_next_swarm_preempted(rig, monkeypatch, capsys):
    rig.store.create(SwarmConfig("broken", "/repo", max_eng=1, max_ci=1, engine="events"))
    real = rig.reactor._preempt

    def preempting(slug, now):
        if slug == "broken":
            raise RuntimeError("broken swarm")
        real(slug, now)

    monkeypatch.setattr(rig.reactor, "_preempt", preempting)
    poll_at(rig, 1_000, 1_000 + preemption.INTERVAL_MS)
    assert len(asks(rig.store, "e2")) == 1
    assert "hub: preemption swarm=broken failed" in capsys.readouterr().err.splitlines()


def test_the_memory_bus_without_a_store_runs_nothing(monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_BUS", raising=False)
    reactor = preemption.Preemption(clock=lambda: 1_000)
    reactor.poll()
    assert reactor._source is None


@pytest.mark.feature("hub-shared-ledger-copy")
def test_a_handed_ledger_copy_preempts_with_the_store_the_pass_connects(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import readiness

    shared = readiness.Source(rig.store, rig.reactor._ledger)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(preemption, "connect", lambda: rig.store)
    rig.reactor = preemption.Preemption(clock=lambda: rig.now.ms, source=shared)
    poll_at(rig, 1_000, 1_000 + preemption.INTERVAL_MS)
    assert len(asks(rig.store, "e2")) == 1
    assert rig.reactor._source is shared
