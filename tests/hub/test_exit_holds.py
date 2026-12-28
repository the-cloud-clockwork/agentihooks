"""The hub keeps one durable record per held hive agent exit naming the check that held it, when the hold began and when
it released, in swarm Redis apart from the hive reports and the controller pod."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit

HIVE = "hive"
LAUNCHED = 900_000
NOW = 1_000_000
MINUTE = 60_000


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[SimpleNamespace]:
    """One engineer the hub started over the bus, whose hive report shows its pane ended, on a fixed hub wall clock."""
    from hooks.context import context_recycle
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hive import execution_events, registry, reports
    from scripts.hub import lease, lifecycle, reconciler
    from scripts.swarm import outage
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    wall = Mock(return_value=NOW)
    monkeypatch.setattr(lease, "wall_ms", wall)
    monkeypatch.setattr(outage, "HOME", tmp_path / "tick")
    clock = Mock(return_value=NOW)
    bus = cast(Any, memory.open_bus(BusConfig()))
    monkeypatch.setattr(reconciler.BusConfig, "from_environ", lambda: SimpleNamespace(backend="nats"))
    monkeypatch.setattr(reconciler, "open_bus", lambda _: bus)
    monkeypatch.setattr(bus, "close", lambda: None)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("rig", "/repo", max_eng=1, max_ci=0, engine="events", repo_origin="/hive/repo"))
    name = store.next_name("rig", "eng")
    assert store.claim("rig", "task", name, 600_000)
    admitted = store.start_execution(
        "rig", AgentRecord(name, "eng", "task", seat="eng-1@rig", state="starting", started_at=LAUNCHED, hive=HIVE)
    )
    store.seats.occupy(admitted.seat, name, LAUNCHED)
    agent = replace(
        admitted,
        state="working",
        harness="claude",
        profile="engineer",
        account="a",
        pane_id="pane",
        launched_at=LAUNCHED,
        conversation_id="conversation",
        idle_ticks=5,
    )
    store.put_agent("rig", agent)
    row = {"id": "task", "state": "claimed", "claimed_by": name, "claim_generation": 7, "done": False}
    ledger: Any = SimpleNamespace(
        task=lambda slug, task_id: dict(row) if (slug, task_id) == ("rig", "task") else None, notices=[]
    )
    ledger.update_task = lambda *args, **kwargs: row.update(args[2])
    ledger.notify = lambda slug, text: ledger.notices.append(text)
    ledger.tasks_where = lambda _slug, states, fields: [dict(row)] if row["state"] in states else []
    ledger.state = lambda _slug: {"tasks": [dict(row)]}
    returned: list[tuple[Any, ...]] = []

    def life() -> Any:
        """A lifecycle reactor as a fresh hub controller process builds it over the same swarm Redis."""
        return lifecycle.Lifecycle(bus, RedisStore(redis), ledger, release=lambda *args: returned.append(args))

    started = Envelope(
        id="started",
        type="execution.started",
        swarm="rig",
        entity="execution",
        key=agent.execution_id,
        version=agent.generation,
        time=LAUNCHED,
        author=HIVE,
        data={
            "name": name,
            "task": "task",
            "hive": HIVE,
            "claim_key": "claim",
            "claim_revision": 1,
            "task_generation": 7,
        },
    )
    execution_events.started(bus, started)
    bus.state("spoke-work").create("claim", json.dumps({"state": "started", "claim_revision": 1}).encode())

    def report(pane_state: str = "exited") -> None:
        """Rewrite the hive report the reconciler reads, with the engineer's pane in ``pane_state``."""
        store.redis.sadd(registry.INDEX, HIVE)
        record = {"slug": "rig", "name": name, "generation": agent.generation, "pane": {"state": pane_state}}
        body = {"observed_at": clock(), "pane_ids": [], "executions": {agent.execution_id: record}}
        store.redis.set(reports.key(HIVE), json.dumps(body))

    report()
    hub = life()
    yield SimpleNamespace(
        bus=bus,
        store=store,
        agent=agent,
        started=started,
        row=row,
        ledger=ledger,
        returned=returned,
        wall=wall,
        clock=clock,
        report=report,
        life=hub,
        fresh=life,
        react=reconciler.Reconciler(bus, store=store, lifecycle=hub, clock=clock),
    )
    redis.close()


def _ended(rig: SimpleNamespace, time: int = NOW, reason: str = "") -> Any:
    """The execution.exited event the spoke published for the engineer at ``time``, ended for ``reason``."""
    data = {**rig.started.data, **({"reason": reason} if reason else {})}
    return replace(rig.started, id=f"exited:{time}", type="execution.exited", time=time, data=data)


def _open_outage(rig: SimpleNamespace, kind: str) -> None:
    """Open a swarm outage of ``kind`` on the tick and share it to the hub through Redis."""
    from scripts.swarm import outage

    outage.observe("rig", kind, [f"{kind} health probe failed"], NOW - 1_000)
    outage.share(rig.store, "rig", NOW)


def _close_outages(rig: SimpleNamespace, at_ms: int) -> None:
    """Close every open swarm outage of the tick at ``at_ms`` and share the result."""
    from scripts.swarm import outage

    for record in outage.open_records("rig"):
        outage.observe("rig", record["kind"], [], at_ms)
    outage.share(rig.store, "rig", at_ms)


def _holds(rig: SimpleNamespace) -> list[dict[str, Any]]:
    """Every hold span the swarm keeps for the engineer's exit, oldest first."""
    from scripts.hub import exit_holds

    [record] = exit_holds.records(rig.store, "rig")
    assert (record["agent"], record["task"], record["hive"]) == (rig.agent.name, "task", HIVE)
    assert (record["execution"], record["generation"]) == (rig.agent.execution_id, rig.agent.generation)
    return record["holds"]


def _span(check: str, began_at: int, released_at: int | None = None) -> dict[str, Any]:
    """One hold span as the record keeps it."""
    return {"check": check, "began_at": began_at, "released_at": released_at}


def _at(rig: SimpleNamespace, wall_ms: int) -> None:
    """Move the hub wall clock to ``wall_ms``."""
    rig.wall.return_value = wall_ms


@contextmanager
def _listing(store: Any, *agents: Any) -> Iterator[None]:
    """Have ``store`` list ``agents`` beside the agents its swarm lists while the block runs, as a hub that read the
    listing before they were dropped sees it."""
    listed = store.listed
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "listed", lambda slug: listed(slug) | {agent.name for agent in agents})
        yield


def _late(rig: SimpleNamespace, check: str, at_ms: int) -> None:
    """Land at ``at_ms`` the ``check`` another hub decided for the engineer from the listing it read before the drop."""
    from scripts.hub import exit_holds

    with _listing(rig.store, rig.agent):
        exit_holds.note(rig.store, "rig", rig.agent, check, at_ms)


def _race(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, write: Callable[[], Any], times: int) -> list[str]:
    """Let another hub run ``write`` on the swarm Redis right after each of the next ``times`` record reads, and
    return every record read."""
    pipeline = rig.store.redis.pipeline
    left: list[int] = [times]
    reads: list[str] = []

    def racing(*args: Any, **kwargs: Any) -> Any:
        """A pipeline whose record reads let the other hub write first."""
        pipe = pipeline(*args, **kwargs)
        read = pipe.hget

        def raced(*fields: str) -> Any:
            """Read the record, then let the other hub write."""
            value = read(*fields)
            reads.append(fields[1])
            if left[0]:
                left[0] -= 1
                write()
            return value

        monkeypatch.setattr(pipe, "hget", raced)
        return pipe

    monkeypatch.setattr(rig.store.redis, "pipeline", racing)
    return reads


@pytest.mark.feature("hub-exit-hold-record")
def test_an_open_provider_outage_hold_records_the_agent_its_check_and_when_it_began(rig: SimpleNamespace) -> None:
    _open_outage(rig, "provider")
    rig.life.handle(_ended(rig))
    assert rig.returned == []
    assert _holds(rig) == [_span("open provider outage", NOW)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_repeated_hold_keeps_its_start_and_the_release_is_written_once(rig: SimpleNamespace) -> None:
    _open_outage(rig, "redis")
    rig.life.handle(_ended(rig, reason="hive-lost"))
    _at(rig, NOW + 5 * MINUTE)
    rig.life.handle(_ended(rig, NOW + 5 * MINUTE, "hive-lost"))
    assert _holds(rig) == [_span("open redis outage", NOW)]
    _close_outages(rig, NOW + 9 * MINUTE)
    _at(rig, NOW + 10 * MINUTE)
    rig.life.handle(_ended(rig, NOW + 10 * MINUTE, "hive-lost"))
    assert len(rig.returned) == 1
    _at(rig, NOW + 15 * MINUTE)
    rig.life.handle(_ended(rig, NOW + 15 * MINUTE, "hive-lost"))
    assert _holds(rig) == [_span("open redis outage", NOW, NOW + 10 * MINUTE)]


@pytest.mark.feature("hub-exit-hold-record")
def test_every_open_outage_kind_is_named_in_its_check(rig: SimpleNamespace) -> None:
    _open_outage(rig, "redis")
    _open_outage(rig, "ledger")
    rig.life.handle(_ended(rig))
    assert _holds(rig) == [_span("open ledger, redis outage", NOW)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_new_check_releases_the_old_span_and_opens_its_own(rig: SimpleNamespace) -> None:
    _open_outage(rig, "provider")
    rig.life.handle(_ended(rig))
    _close_outages(rig, NOW + 4 * MINUTE)
    _at(rig, NOW + 5 * MINUTE)
    rig.life.handle(_ended(rig, NOW + 5 * MINUTE))
    assert _holds(rig) == [
        _span("open provider outage", NOW, NOW + 5 * MINUTE),
        _span("resume order unanswered", NOW + 5 * MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_pending_outage_resume_records_its_check(rig: SimpleNamespace) -> None:
    from scripts.swarm import idle, resume

    observed = SimpleNamespace(state=idle.IDLE, provider_error="overloaded", typed="", prompt_title="")
    runtime = cast(Any, SimpleNamespace(live_names=lambda: {rig.agent.name}, observe=lambda _agent: observed))
    _open_outage(rig, "provider")
    resume.track_outages("rig", rig.store, runtime, {"task": dict(rig.row)}, NOW)
    _close_outages(rig, NOW + 1_000)
    assert resume.recovery_pending(rig.store, "rig", rig.agent)
    rig.life.handle(_ended(rig))
    assert rig.returned == []
    assert _holds(rig) == [_span("outage resume pending", NOW)]


@pytest.mark.feature("hub-exit-hold-record")
def test_an_ordered_resume_holds_as_unanswered_until_its_deadline_then_releases(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import RESUME_DEADLINE_MS

    rig.react.poll()
    _at(rig, NOW + RESUME_DEADLINE_MS - 1)
    rig.life.handle(_ended(rig, NOW + RESUME_DEADLINE_MS - 1))
    assert _holds(rig) == [_span("resume order unanswered", NOW)]
    _at(rig, NOW + RESUME_DEADLINE_MS)
    rig.life.handle(_ended(rig, NOW + RESUME_DEADLINE_MS))
    assert len(rig.returned) == 1
    assert _holds(rig) == [_span("resume order unanswered", NOW, NOW + RESUME_DEADLINE_MS)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_resume_the_hive_answered_done_records_its_check(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import DONE, Ack, CommandOrder, Orders, answer

    rig.react.poll()
    orders = Orders(rig.store.redis)
    [(_, fields)] = rig.store.redis.xrange(orders.commands(HIVE))
    order = CommandOrder(**json.loads(fields["order"]))
    answer(rig.store.redis, orders.command_receipt(HIVE, order.id), Ack(DONE, {"host_id": HIVE}))
    _at(rig, NOW + MINUTE)
    rig.life.handle(_ended(rig, NOW + MINUTE))
    assert _holds(rig) == [
        _span("resume order unanswered", NOW, NOW + MINUTE),
        _span("resume order done", NOW + MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-record")
def test_an_exit_older_than_the_resumed_launch_records_its_check(rig: SimpleNamespace) -> None:
    from scripts.hive.orders import Consumer
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.react.poll()
    runtime = Mock()
    runtime.recover.return_value = Outcome(
        "recover", Status.OK, "local", Placed("pane-2", "claude", "a", launched_at=1_150_000)
    )
    runtime.reap.return_value = SimpleNamespace(ok=True)
    consumer = Consumer(rig.store.redis, HIVE, runtime)
    consumer.offbeat = consumer.run_resume
    consumer.poll_commands()
    _at(rig, NOW + MINUTE)
    rig.life.handle(_ended(rig, LAUNCHED + 1))
    assert _holds(rig) == [
        _span("resume order unanswered", NOW, NOW + MINUTE),
        _span("exit predates its resume", NOW + MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-record")
def test_the_record_outlives_the_controller_and_the_hive_report_rewrite(rig: SimpleNamespace) -> None:
    from scripts.hive import reports
    from scripts.hub import exit_holds
    from scripts.swarm.store import RedisStore

    _open_outage(rig, "provider")
    rig.life.handle(_ended(rig, reason="hive-lost"))
    rig.report("working")
    rig.store.redis.delete(reports.key(HIVE))
    assert exit_holds.records(RedisStore(rig.store.redis), "rig")[0]["holds"] == [_span("open provider outage", NOW)]
    _close_outages(rig, NOW + 20 * MINUTE)
    _at(rig, NOW + 21 * MINUTE)
    rig.fresh().handle(_ended(rig, NOW + 21 * MINUTE, "hive-lost"))
    assert _holds(rig) == [_span("open provider outage", NOW, NOW + 21 * MINUTE)]


@pytest.mark.feature("hub-exit-hold-record")
def test_an_exit_no_check_holds_writes_no_record(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    rig.life.handle(_ended(rig, reason="hive-lost"))
    assert len(rig.returned) == 1
    assert exit_holds.records(rig.store, "rig") == []
    assert not rig.store.redis.exists(rig.store.key("rig", exit_holds.KEY))


@pytest.mark.feature("hub-exit-hold-record")
def test_past_its_cap_the_swarm_drops_the_exit_released_longest_ago_and_never_an_open_hold(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hub import exit_holds

    monkeypatch.setattr(exit_holds, "ROWS", 3)
    agents = [replace(rig.agent, execution_id=f"ex-{index}", name=f"engineer-{index}") for index in range(5)]
    with _listing(rig.store, *agents):
        exit_holds.note(rig.store, "rig", agents[0], "open provider outage", MINUTE)
        for index, agent in enumerate(agents[1:], start=2):
            exit_holds.note(rig.store, "rig", agent, "open redis outage", index * MINUTE)
            exit_holds.note(rig.store, "rig", agent, "", index * MINUTE + 1)
    assert [record["agent"] for record in exit_holds.records(rig.store, "rig")] == [
        "engineer-0",
        "engineer-3",
        "engineer-4",
    ]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_release_another_hub_writes_between_read_and_write_is_read_again(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hub import exit_holds

    exit_holds.note(rig.store, "rig", rig.agent, "open provider outage", NOW)
    field = f"{rig.agent.execution_id}:{rig.agent.generation}"
    reads = _race(rig, monkeypatch, lambda: exit_holds.note(rig.store, "rig", rig.agent, "", NOW + MINUTE), 1)
    exit_holds.note(rig.store, "rig", rig.agent, "", NOW + 2 * MINUTE)
    assert reads == [field, field, field]
    assert _holds(rig) == [_span("open provider outage", NOW, NOW + MINUTE)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_record_another_hub_keeps_rewriting_is_read_again_until_its_write_lands(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hub import exit_holds

    key, writes = rig.store.key("rig", exit_holds.KEY), iter(range(3))
    field = f"{rig.agent.execution_id}:{rig.agent.generation}"

    def rewrite() -> None:
        """Another hub writes an open hold of another exit."""
        rig.store.redis.hset(key, "other", json.dumps({"holds": [_span("open redis outage", next(writes))]}))

    reads = _race(rig, monkeypatch, rewrite, 3)
    exit_holds.note(rig.store, "rig", rig.agent, "open provider outage", NOW)
    assert reads == [field] * 4
    assert sorted(rig.store.redis.hkeys(key)) == sorted([field, "other"])
    assert json.loads(rig.store.redis.hget(key, field))["holds"] == [_span("open provider outage", NOW)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_release_past_the_cap_keeps_the_record_it_writes(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hub import exit_holds

    monkeypatch.setattr(exit_holds, "ROWS", 1)
    first, second = (replace(rig.agent, execution_id=f"ex-{index}", name=f"engineer-{index}") for index in range(2))
    with _listing(rig.store, first, second):
        exit_holds.note(rig.store, "rig", first, "open provider outage", MINUTE)
        exit_holds.note(rig.store, "rig", second, "open redis outage", 2 * MINUTE)
        exit_holds.note(rig.store, "rig", first, "", 3 * MINUTE)
    kept = [(record["agent"], record["holds"][-1]["released_at"]) for record in exit_holds.records(rig.store, "rig")]
    assert kept == [("engineer-0", 3 * MINUTE), ("engineer-1", None)]


@pytest.mark.feature("hub-exit-hold-record")
@pytest.mark.parametrize("stale_released_at", [2 * MINUTE, 18 * MINUTE])
def test_swarm_status_names_each_held_exit_with_its_check(
    stale_released_at: int,
    env: Any,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hub import exit_holds
    from scripts.swarm import cli
    from scripts.swarm.store import AgentRecord

    swarm, _, _ = env
    run("sw", "create", "--repo", "/repo")
    held = AgentRecord("engineer@a", "eng", "t1", hive="hive-a", execution_id="ex-a", generation=2)
    freed = AgentRecord("engineer@b", "eng", "t2", hive="hive-b", execution_id="ex-b", generation=1)
    stale = AgentRecord("engineer@c", "eng", "t3", hive="hive-c", execution_id="ex-c", generation=1)
    with _listing(swarm, held, freed, stale):
        exit_holds.note(swarm, "sw", stale, "open ledger outage", MINUTE)
        exit_holds.note(swarm, "sw", stale, "", stale_released_at)
        exit_holds.note(swarm, "sw", freed, "resume order unanswered", 24 * 60 * MINUTE + 3 * MINUTE)
        exit_holds.note(swarm, "sw", freed, "", 24 * 60 * MINUTE + 5 * MINUTE)
        exit_holds.note(swarm, "sw", held, "open provider outage", 24 * 60 * MINUTE + 4 * MINUTE)
    monkeypatch.setattr(cli, "now_ms", lambda: 24 * 60 * MINUTE + 18 * MINUTE)

    run("sw", "status")

    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line.startswith(("exit held", "exit hold"))] == [
        "exit hold released  engineer@b  task t2  hive hive-b  resume order unanswered  00:03 to 00:05 UTC",
        "exit held  engineer@a  task t1  hive hive-a  open provider outage  since 00:04 UTC  14 minutes",
    ]


def _settled(rig: SimpleNamespace, stale: bool) -> None:
    """Hold the engineer's exit on an open redis outage, release it once the outage closed so the hub drops the agent,
    then, when ``stale``, land the decision another hub made while the outage was still open."""
    _open_outage(rig, "redis")
    rig.life.handle(_ended(rig, reason="hive-lost"))
    _close_outages(rig, NOW + 4 * MINUTE)
    _at(rig, NOW + 5 * MINUTE)
    rig.life.handle(_ended(rig, NOW + 5 * MINUTE, "hive-lost"))
    assert len(rig.returned) == 1
    assert rig.agent.name not in rig.store.listed("rig")
    if stale:
        _late(rig, "open redis outage", NOW + 5 * MINUTE + 1_000)


def _pass_at(rig: SimpleNamespace, at_ms: int) -> None:
    """Run the hub reconciler pass due at ``at_ms``."""
    rig.clock.return_value = at_ms
    rig.react.poll()


def _race_scan(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, write: Callable[[], Any]) -> None:
    """Let another hub run ``write`` on the swarm Redis right after the next whole read of the exit holds hash."""
    from scripts.hub import exit_holds

    pipeline, key, left = rig.store.redis.pipeline, rig.store.key("rig", exit_holds.KEY), [1]

    def racing(*args: Any, **kwargs: Any) -> Any:
        """A pipeline whose next exit holds read lets the other hub write first."""
        pipe = pipeline(*args, **kwargs)
        read = pipe.hgetall

        def raced(name: str) -> Any:
            """Read the hash, then let the other hub write."""
            value = read(name)
            if left[0] and name == key:
                left[0] -= 1
                write()
            return value

        monkeypatch.setattr(pipe, "hgetall", raced)
        return pipe

    monkeypatch.setattr(rig.store.redis, "pipeline", racing)


@pytest.mark.feature("hub-exit-hold-release-on-drop")
def test_a_stale_hold_another_hub_notes_after_the_agent_dropped_releases_at_the_next_pass(
    rig: SimpleNamespace,
) -> None:
    _settled(rig, stale=True)
    _pass_at(rig, NOW + 10 * MINUTE)
    assert _holds(rig) == [
        _span("open redis outage", NOW, NOW + 5 * MINUTE),
        _span("open redis outage", NOW + 5 * MINUTE + 1_000, NOW + 10 * MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-release-on-drop")
def test_a_released_hold_of_a_dropped_agent_keeps_its_release_through_a_pass(rig: SimpleNamespace) -> None:
    _settled(rig, stale=False)
    _pass_at(rig, NOW + 10 * MINUTE)
    assert _holds(rig) == [_span("open redis outage", NOW, NOW + 5 * MINUTE)]


@pytest.mark.feature("hub-exit-hold-release-on-drop")
def test_a_held_exit_of_a_listed_agent_stays_held_through_a_pass(rig: SimpleNamespace) -> None:
    _open_outage(rig, "provider")
    rig.life.handle(_ended(rig))
    _pass_at(rig, NOW + 10 * MINUTE)
    assert rig.agent.name in rig.store.listed("rig")
    assert _holds(rig) == [_span("open provider outage", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-drop")
def test_a_decision_another_hub_writes_between_the_release_read_and_write_is_read_again(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settled(rig, stale=True)
    _race_scan(rig, monkeypatch, lambda: _late(rig, "resume order unanswered", NOW + 6 * MINUTE))
    _pass_at(rig, NOW + 10 * MINUTE)
    assert _holds(rig) == [
        _span("open redis outage", NOW, NOW + 5 * MINUTE),
        _span("open redis outage", NOW + 5 * MINUTE + 1_000, NOW + 6 * MINUTE),
        _span("resume order unanswered", NOW + 6 * MINUTE, NOW + 10 * MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-release-on-drop")
def test_a_stale_hold_noted_after_the_pass_clock_releases_at_its_begin(rig: SimpleNamespace) -> None:
    _settled(rig, stale=False)
    _late(rig, "open redis outage", NOW + 10 * MINUTE + 1_000)
    _pass_at(rig, NOW + 10 * MINUTE)
    assert _holds(rig) == [
        _span("open redis outage", NOW, NOW + 5 * MINUTE),
        _span("open redis outage", NOW + 10 * MINUTE + 1_000, NOW + 10 * MINUTE + 1_000),
    ]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_release_noted_before_its_hold_began_ends_when_it_began(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    exit_holds.note(rig.store, "rig", rig.agent, "open provider outage", NOW)
    exit_holds.note(rig.store, "rig", rig.agent, "", NOW - MINUTE)
    assert _holds(rig) == [_span("open provider outage", NOW, NOW)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_note_for_an_agent_the_swarm_no_longer_lists_opens_no_hold(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    _settled(rig, stale=False)
    exit_holds.note(rig.store, "rig", rig.agent, "open redis outage", NOW + 6 * MINUTE)
    assert _holds(rig) == [_span("open redis outage", NOW, NOW + 5 * MINUTE)]


@pytest.mark.feature("hub-exit-hold-record")
def test_a_note_for_an_unlisted_agent_with_no_record_writes_no_record(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    gone = replace(rig.agent, execution_id="ex-gone", name="engineer-gone")
    exit_holds.note(rig.store, "rig", gone, "open provider outage", NOW)
    assert exit_holds.records(rig.store, "rig") == []
    assert not rig.store.redis.exists(rig.store.key("rig", exit_holds.KEY))


@pytest.mark.feature("hub-exit-hold-record")
def test_a_new_check_for_an_unlisted_agent_releases_its_open_hold_and_opens_none(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    _settled(rig, stale=True)
    exit_holds.note(rig.store, "rig", rig.agent, "resume order unanswered", NOW + 6 * MINUTE)
    assert _holds(rig) == [
        _span("open redis outage", NOW, NOW + 5 * MINUTE),
        _span("open redis outage", NOW + 5 * MINUTE + 1_000, NOW + 6 * MINUTE),
    ]


def _resumed(rig: SimpleNamespace, launched_at: int) -> None:
    """Hold the engineer's exit with the resume order of a reconciler pass, then let its hive reopen it in a new pane
    launched at ``launched_at``."""
    from scripts.hive.orders import Consumer
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.react.poll()
    runtime = Mock()
    placed = Placed("pane-2", "claude", "a", launched_at=launched_at)
    runtime.recover.return_value = Outcome("recover", Status.OK, "local", placed)
    runtime.reap.return_value = SimpleNamespace(ok=True)
    consumer = Consumer(rig.store.redis, HIVE, runtime)
    consumer.offbeat = consumer.run_resume
    consumer.poll_commands()


def _next_pass(rig: SimpleNamespace, pane_state: str, observed_at: int, generation: int | None = None) -> int:
    """Run the reconciler pass due after the first over a hive report observed at ``observed_at`` that hosts the
    engineer's execution, at ``generation`` when given, with its pane in ``pane_state``; return the pass time."""
    shown = rig.agent.generation if generation is None else generation
    record = {"slug": "rig", "name": rig.agent.name, "generation": shown, "pane": {"state": pane_state}}
    return _pass(rig, {"observed_at": observed_at, "pane_ids": [], "executions": {rig.agent.execution_id: record}})


def _admitted(rig: SimpleNamespace, pane_state: str, observed_at: int, generation: int) -> dict[str, Any]:
    """A hive report observed at ``observed_at`` that lists the engineer's new pane and reports its execution among
    those it was admitted to run, at ``generation``, with its pane in ``pane_state``."""
    entry = {"generation": generation, "pane": {"state": pane_state}}
    return {
        "observed_at": observed_at,
        "pane_ids": ["pane-2"],
        "executions": {},
        "admitted": {rig.agent.execution_id: entry},
    }


def _pass(rig: SimpleNamespace, body: dict[str, Any], at: int | None = None, hive: str = HIVE) -> int:
    """Run the reconciler pass due at ``at``, by default one pass interval after the first, over ``body`` as the report
    of ``hive``; return the pass time."""
    from scripts.hive import registry, reports
    from scripts.hub import reconciler

    seen = NOW + reconciler.INTERVAL_MS if at is None else at
    rig.store.redis.sadd(registry.INDEX, hive)
    rig.store.redis.set(reports.key(hive), json.dumps(body))
    rig.clock.return_value = seen
    rig.react.poll()
    return seen


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
@pytest.mark.parametrize(
    ("pane_state", "observed_at"),
    [
        pytest.param("working", NOW + MINUTE, id="observed at the resumed launch"),
        pytest.param("idle", NOW + 5 * MINUTE, id="observed at the pass"),
    ],
)
def test_a_resumed_agent_the_reconciler_sees_live_releases_its_hold(
    rig: SimpleNamespace, pane_state: str, observed_at: int
) -> None:
    from scripts.hub import exit_holds

    _resumed(rig, NOW + MINUTE)
    seen = _next_pass(rig, pane_state, observed_at)
    assert _holds(rig) == [_span("resume order unanswered", NOW, seen)]
    assert [line.split("  ")[0] for line in exit_holds.status_lines(rig.store, "rig", seen)] == ["exit hold released"]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_late_exit_of_the_old_pane_releases_once_the_new_pane_is_seen_live(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + MINUTE)
    _at(rig, NOW + MINUTE)
    rig.life.handle(_ended(rig, LAUNCHED + 1))
    seen = _next_pass(rig, "working", NOW + 2 * MINUTE)
    assert _holds(rig) == [
        _span("resume order unanswered", NOW, NOW + MINUTE),
        _span("exit predates its resume", NOW + MINUTE, seen),
    ]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
@pytest.mark.parametrize("pane_state", ["unknown", "exited"])
def test_a_pane_the_hive_reports_unknown_or_ended_keeps_the_hold(rig: SimpleNamespace, pane_state: str) -> None:
    _resumed(rig, NOW + MINUTE)
    _next_pass(rig, pane_state, NOW + 2 * MINUTE)
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_report_observed_before_the_resumed_launch_keeps_the_hold(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + 2 * MINUTE)
    _next_pass(rig, "working", NOW + 2 * MINUTE - 1)
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_live_entry_of_another_generation_keeps_the_hold(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + MINUTE)
    _next_pass(rig, "working", NOW + 2 * MINUTE, rig.agent.generation + 1)
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_live_agent_with_no_hold_writes_no_record(rig: SimpleNamespace) -> None:
    from scripts.hub import exit_holds

    rig.report("working")
    rig.react.poll()
    assert not rig.store.redis.exists(rig.store.key("rig", exit_holds.KEY))


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_resumed_hub_admitted_agent_its_hive_reports_live_releases_its_hold(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + MINUTE)
    seen = _pass(rig, _admitted(rig, "working", NOW + 2 * MINUTE, rig.agent.generation))
    assert _holds(rig) == [_span("resume order unanswered", NOW, seen)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
@pytest.mark.parametrize(
    ("pane_state", "generations_ahead"),
    [pytest.param("unknown", 0, id="pane unknown"), pytest.param("working", 1, id="another generation")],
)
def test_an_admitted_entry_not_live_for_this_generation_keeps_the_hold(
    rig: SimpleNamespace, pane_state: str, generations_ahead: int
) -> None:
    _resumed(rig, NOW + MINUTE)
    _pass(rig, _admitted(rig, pane_state, NOW + 2 * MINUTE, rig.agent.generation + generations_ahead))
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
@pytest.mark.parametrize(
    ("pane_state", "generations_ahead"),
    [pytest.param("working", 1, id="another generation"), pytest.param("unknown", 0, id="pane unknown")],
)
def test_a_hosted_entry_not_live_for_this_generation_outranks_a_live_admitted_entry(
    rig: SimpleNamespace, pane_state: str, generations_ahead: int
) -> None:
    _resumed(rig, NOW + MINUTE)
    body = _admitted(rig, "working", NOW + 2 * MINUTE, rig.agent.generation)
    hosted = {
        "slug": "rig",
        "name": rig.agent.name,
        "generation": rig.agent.generation + generations_ahead,
        "pane": {"state": pane_state},
    }
    body["executions"] = {rig.agent.execution_id: hosted}
    _pass(rig, body)
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_report_that_lists_no_entry_for_the_execution_keeps_the_hold(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + MINUTE)
    _pass(rig, {"observed_at": NOW + 2 * MINUTE, "pane_ids": ["pane-2"], "executions": {}})
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_live_report_older_than_one_pass_interval_keeps_the_hold(rig: SimpleNamespace) -> None:
    from scripts.hub import reconciler

    _resumed(rig, NOW + MINUTE)
    entry = {"slug": "rig", "name": rig.agent.name, "generation": rig.agent.generation, "pane": {"state": "working"}}
    body = {"observed_at": NOW + MINUTE + 1, "pane_ids": [], "executions": {rig.agent.execution_id: entry}}
    _pass(rig, body, NOW + MINUTE + reconciler.INTERVAL_MS + 2)
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_live_report_from_a_hive_its_start_does_not_name_keeps_the_hold(rig: SimpleNamespace) -> None:
    _resumed(rig, NOW + MINUTE)
    moved = replace(rig.store.execution_registry.get("rig", rig.agent.execution_id), hive="hive-b")
    rig.store.put_agent("rig", moved)
    _pass(rig, _admitted(rig, "working", NOW + 2 * MINUTE, rig.agent.generation), hive="hive-b")
    assert _holds(rig) == [_span("resume order unanswered", NOW)]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_an_outage_hold_releases_on_a_live_pane_and_the_next_exit_opens_it_again(rig: SimpleNamespace) -> None:
    _open_outage(rig, "provider")
    rig.life.handle(_ended(rig, reason="hive-lost"))
    seen = _next_pass(rig, "working", NOW + 2 * MINUTE)
    _at(rig, seen + MINUTE)
    rig.life.handle(_ended(rig, seen + MINUTE, "hive-lost"))
    assert _holds(rig) == [
        _span("open provider outage", NOW, seen),
        _span("open provider outage", seen + MINUTE),
    ]


@pytest.mark.feature("hub-exit-hold-release-on-live-pane")
def test_a_pass_that_hands_an_exit_to_the_lifecycle_keeps_the_hold_it_opens(rig: SimpleNamespace) -> None:
    from scripts.hive import presence
    from scripts.hub import reconciler

    _open_outage(rig, "provider")
    presence.beat(rig.bus, HIVE, LAUNCHED)
    rig.bus.state(reconciler.BUCKET).create(reconciler.COMPLETED, str(NOW).encode())
    for at in range(NOW, NOW + reconciler.INTERVAL_MS, reconciler.LOOK_MS):
        _pass_at(rig, at)
    _next_pass(rig, "working", NOW + 2 * MINUTE)
    assert _holds(rig) == [_span("open provider outage", NOW)]
