"""Red first: the front door master's ruling on a resume that never joins.

"a resume of the same agent on the same hive counts as the one successor, if the record shows one owner of the
task at every moment; a resume that has not joined within the time the play proves gives way to a new launch, and
the late one may not act any more. Play that case red first."

Today `scripts.hub.lifecycle.Lifecycle` holds an exit whose resume order is unanswered for the whole
`RESUME_DEADLINE_MS` (thirty minutes, `scripts.hive.orders.RESUME_DEADLINE_MS`), far past the six hundred seconds
the power cut's whole play aims for (`tests.chaos.gate.AIM_S`). This test plays the ruling's case with a fake clock,
not the thirty minutes themselves: a dead agent's resume is ordered and never answered; the task must give way to a
fresh launch within `AIM_S` of the order, and once the late hive answers after that, its answer must not act. Both
are red today: nothing gives the task away before the deadline, and nothing refuses a late answer once one has.
"""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from tests.chaos.gate import AIM_S

pytestmark = pytest.mark.unit

HIVE = "chaos-hive"
SLUG = "late-resume"
NOW = 1_000_000
LAUNCHED = 900_000
AIM_MS = int(AIM_S * 1000)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from hooks.context import context_recycle
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hive import execution_events, registry, reports
    from scripts.hub import lifecycle, reconciler
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    clock = Mock(return_value=NOW)
    bus = cast(Any, memory.open_bus(BusConfig()))
    monkeypatch.setattr(reconciler.BusConfig, "from_environ", lambda: SimpleNamespace(backend="nats"))
    monkeypatch.setattr(reconciler, "open_bus", lambda _: bus)
    monkeypatch.setattr(bus, "close", lambda: None)
    monkeypatch.setattr(context_recycle, "_used", lambda session: 240_000)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, engine="events", repo_origin="/hive/repo"))
    name = store.next_name(SLUG, "eng")
    assert store.claim(SLUG, "task", name, 600_000)
    admitted = store.start_execution(
        SLUG,
        AgentRecord(name, "eng", "task", seat="eng-1@late-resume", state="starting", started_at=LAUNCHED, hive=HIVE),
    )
    store.seats.occupy(admitted.seat, name, LAUNCHED)
    agent = replace(
        admitted,
        state="working",
        harness="chaos",
        profile="engineer",
        account="a",
        pane_id="stand-in:pane",
        launched_at=LAUNCHED,
        conversation_id="conversation",
        idle_ticks=5,
    )
    store.put_agent(SLUG, agent)
    row = {"id": "task", "state": "claimed", "claimed_by": name, "claim_generation": 7, "done": False}
    ledger: Any = SimpleNamespace(
        task=lambda slug, task_id: dict(row) if (slug, task_id) == (SLUG, "task") else None, writes=[], notices=[]
    )

    def update(*args: Any, **kwargs: Any) -> None:
        ledger.writes.append((args, kwargs))
        row.update(args[2])

    ledger.update_task = update
    ledger.tasks_where = lambda _slug, states, fields: [dict(row)] if row["state"] in states else []
    ledger.notify = lambda slug, text: ledger.notices.append(text if slug == SLUG else f"{slug}: {text}")
    returned: list[Any] = []
    life = lifecycle.Lifecycle(bus, store, ledger, release=lambda *args: returned.append(args))
    started = Envelope(
        id="started",
        type="execution.started",
        swarm=SLUG,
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
        store.redis.sadd(registry.INDEX, HIVE)
        record = {"slug": SLUG, "name": name, "generation": agent.generation, "pane": {"state": pane_state}}
        body = {"observed_at": clock(), "pane_ids": [], "executions": {agent.execution_id: record}}
        store.redis.set(reports.key(HIVE), json.dumps(body))

    report()
    react = reconciler.Reconciler(bus, store=store, lifecycle=life, clock=clock)
    return SimpleNamespace(
        bus=bus,
        store=store,
        agent=agent,
        started=started,
        row=row,
        ledger=ledger,
        returned=returned,
        clock=clock,
        report=report,
        life=life,
        react=react,
    )


def _ended(rig: SimpleNamespace, name: str, time: int) -> Any:
    return replace(rig.started, id=f"exited:{name}", type="execution.exited", time=time, data=dict(rig.started.data))


def _ordered_at(rig: SimpleNamespace) -> int:
    entry = rig.bus.state("spoke-work").get("claim")
    return json.loads(entry.value)["resume"]["ordered_at"]


@pytest.mark.feature("late-resume-gives-way-within-the-aim")
def test_an_unanswered_resume_gives_the_task_to_a_fresh_launch_within_the_aim_not_the_full_deadline(
    rig: SimpleNamespace,
) -> None:
    """The ruling: a resume that has not joined within the time the play proves gives way to a new launch. Today
    nothing gives the task away before RESUME_DEADLINE_MS (thirty minutes); this fails at AIM_S (six hundred
    seconds), the time the whole play's gate already measures against."""
    rig.react.poll()
    ordered_at = _ordered_at(rig)

    rig.life.handle(_ended(rig, "within-the-aim", ordered_at + AIM_MS))

    assert len(rig.returned) == 1, (
        "the task still waits for the resume order; the hub held it for the full thirty minute "
        "RESUME_DEADLINE_MS instead of giving it away within the play's aim of six hundred seconds"
    )
    assert rig.ledger.notices == [
        f"Starting a fresh agent after {rig.agent.name} ended because resume failed: its hive never answered."
    ]


@pytest.mark.feature("late-resume-may-not-act")
def test_a_late_resume_answer_after_the_task_gave_way_may_not_act(rig: SimpleNamespace) -> None:
    """The ruling's second half: once a resume order's deadline is past and a new launch has taken the task, the
    late hive's answer may not act any more. Today the hub holds the exit for the full RESUME_DEADLINE_MS, so the
    task never gave way at AIM_S for this answer to arrive late against; nothing refuses it either."""
    from scripts.hive.orders import DONE, Ack, CommandOrder, Orders, answer

    rig.react.poll()
    entries = rig.store.redis.xrange(Orders(rig.store.redis).commands(HIVE))
    [order] = [CommandOrder(**json.loads(fields["order"])) for _, fields in entries]
    ordered_at = _ordered_at(rig)
    rig.life.handle(_ended(rig, "within-the-aim", ordered_at + AIM_MS))
    assert len(rig.returned) == 1, "the task must have given way to a fresh launch before the late answer arrives"

    receipt = Orders(rig.store.redis).command_receipt(HIVE, order.id)
    answer(rig.store.redis, receipt, Ack(DONE, {"host_id": HIVE}))

    assert rig.row["claimed_by"] != rig.agent.name, "the late resume's answer must not win the task back"
