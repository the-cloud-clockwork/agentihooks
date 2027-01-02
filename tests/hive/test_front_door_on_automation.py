"""The workstation falls silent with no second master, and the automation machine has no worker places: the real
failover and master steps run over the settings of 2 January 2027, and each front door duty names its carrier."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import admission, headroom, registry
from scripts.hive.launch import Selection
from scripts.inbox.store import InboxStore
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import lease, master_move, progress_email, seat_crons
from scripts.swarm.store import MASTER, SLAVE, AgentRecord
from scripts.swarm_v2 import front_door, stand_in
from scripts.swarm_v2.runtime.base import SpawnRequest
from tests.hive.test_controller_launch import begin_placed, write_hive
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_master_refill_deployed_shape import _ledger
from tests.swarm.client_class import client_class

MINUTE = 60_000
SILENT_MS = 301_000
FRONT, BESIDE = "master@fixture", "slave@fixture"
LOGINS = [
    {"harness": "claude", "account": "first", "slot": 1, "week_left": 52.0, "protected": "a slave on root"},
    {"harness": "claude", "account": "second", "slot": 2, "week_left": 3.0},
    {"harness": "claude", "account": "third", "slot": 3, "week_left": 3.0},
]
DUTIES = ("page chat", "progress email", "operator answers", "seat mail", "master cron", "slave cron")


def measured(setup: SimpleNamespace, hive: str, **changes: Any) -> None:
    reading = {
        "cpus": 4,
        "load5": 0.1,
        "available_mb": 5203,
        "total_mb": 8192,
        "measured_at": lease.now_ms(setup.store),
        **changes,
    }
    setup.store.redis.set(headroom.key(hive), json.dumps(reading))


def todays_hives(setup: SimpleNamespace) -> None:
    now = lease.now_ms(setup.store)
    shared = {"ui": "yes", "master_logins": LOGINS, "master_login_enabled": "yes", "slots": []}
    setup.config = setup.store.update(setup.config.slug, master_hives=["root", "automation"])
    write_hive(setup, excluded=["master", "expert"], max_agents=20)
    write_hive(setup, id="root", excluded=["eng", "ci"], max_agents=19, prefer={"master": 1}, **shared)
    write_hive(setup, id="automation", excluded=["expert"], max_agents=0, prefer={"master": 2}, **shared)
    measured(setup, "root", cpus=16, available_mb=25_572, total_mb=64 * 1024)
    measured(setup, "automation")
    for hive in ("root", "automation", "remote"):
        registry.beat(setup.store.redis, hive, {"heartbeat_at": now})


class Replay:
    def __init__(self, setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        from scripts.hive import orders
        from scripts.swarm import controller, ledger_client, tick
        from scripts.swarm.profile_choice import ProfileDecision
        from scripts.swarm_v2.runtime.base import Outcome, RuntimeRouter, Status
        from scripts.swarm_v2.runtime.routed import RoutedRuntime

        self.setup, self.patch, self.home = setup, monkeypatch, home
        self.store, self.slug, self.now = setup.store, setup.config.slug, lease.now_ms(setup.store)
        monkeypatch.setattr(seat_crons, "scheduler", lambda slug: seat_crons.document(setup.store, slug))
        self.live: set[str] = set()
        monkeypatch.setenv(controller.POD_NAME, "agentihooks-swarm-controller-0")
        monkeypatch.setenv("SWARM_HIVE_ID", "controller-pod")
        monkeypatch.delenv("AGENTIHOOKS_MASTER_DOWN_MINUTES", raising=False)
        monkeypatch.setattr(controller, "_workstation_herdr", lambda memo=None: False)
        client = SimpleNamespace(join=lambda *args: None, say=lambda *args: None)
        monkeypatch.setattr(ledger_client, "LedgerClient", client_class(client))
        setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
        setup.herdr.live_names.side_effect = lambda: set(self.live)
        setup.herdr.observe.return_value = SimpleNamespace(state="unknown")
        setup.herdr.retire.return_value = False
        setup.herdr.refusal.return_value = {"process": "unseen", "refusal": "its hive is silent"}
        fenced = controller.FencedRuntime(
            setup.store, self.slug, setup.held, RoutedRuntime(setup.herdr, RuntimeRouter([])), "compose"
        )
        machine = Mock()
        machine.spawn.return_value = Outcome(
            "spawn",
            Status.OK,
            "local",
            tick.Placed("pane", "claude", "first", profile="master", profile_decision={"validation": {"pid": 12}}),
        )
        machine.namespace.return_value = "namespace"
        machine.table.return_value = {12: SimpleNamespace(start_time=34)}
        consumer = orders.Consumer(setup.store.redis, "automation", machine)
        launch: Any = fenced.runtime.hive_launch
        launch.opening = lambda request: f"opening for {request.name}"
        launch.sleep = lambda _: begin_placed(consumer)
        self.runtime: Any = fenced
        self.front, self.slave = self.sit(MASTER), self.sit(SLAVE)

    def sit(self, lane: str) -> AgentRecord:
        name = self.store.next_name(self.slug, lane)
        began = self.now - 60 * MINUTE
        record = AgentRecord(
            name,
            lane,
            lane,
            seat=f"{lane}@{self.slug}",
            hive="root",
            runtime_target={"host_id": "root"},
            harness="claude",
            account="first",
            route_kind="master-login",
            state="working",
            started_at=began,
            launched_at=began,
        )
        agent = self.store.start_execution(self.slug, record)
        self.store.seats.occupy(agent.seat, name, began)
        self.live.add(name)
        return agent

    def silence(self) -> None:
        registry.beat(self.store.redis, "root", {"heartbeat_at": self.now - SILENT_MS})
        self.live -= {self.front.name, self.slave.name}

    def values(self, minute: int) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "store": self.store,
            "ledger": _ledger(),
            "runtime": self.runtime,
            "now_ms": self.now + minute * MINUTE,
            "config": self.store.config(self.slug),
            "doc": {"tasks": []},
        }

    def start(self) -> list[str]:
        """Every master pass of the down window, the forced launch at its end included."""
        from scripts.swarm import tick, tick_master
        from scripts.tick.steps import masters

        said: list[str] = []
        for minute in range(int(tick_master.down_minutes(os.environ)) + 1):
            said += masters._tick_master(tick, self.values(minute).__getitem__)
        if successor := self.successor():
            self.live.add(successor.name)
        return said

    def clear_lost(self, after_ms: int) -> list[str]:
        """The tick step that drops the agents of a hive that stopped reporting, run that long after the silence."""
        from scripts.tick.steps import agents

        at = self.now + after_ms
        registry.beat(self.store.redis, "automation", {"heartbeat_at": at})
        return agents._reap(self.slug, self.store, _ledger(), self.runtime, {}, at)

    def successor(self) -> AgentRecord | None:
        agents = self.store.agents(self.slug)
        return next((agent for agent in agents if agent.lane == MASTER and agent.name != self.front.name), None)

    def holder(self, item_id: str) -> str:
        """The live agent in the seat an item waits at."""
        item = InboxStore(self.store.redis).find(item_id, "test")
        assert item is not None
        occupant = self.store.seats.occupant(item.address).occupant
        return occupant if occupant in self.live else ""

    def chats(self, name: str) -> bool:
        context = SimpleNamespace(author=lambda by: by, refused=[])
        door = front_door.Door(self.slug, connect=lambda: self.store.redis, home=self.home)
        return door.apply({}, {"op": "add", "thread": "chat", "id": "one", "by": name}, context, lambda *_: True)

    def mails(self, name: str) -> bool:
        lane = SLAVE if name == self.slave.name else MASTER
        for key, value in (("SWARM", self.slug), ("AGENT_NAME", name), ("SWARM_LANE", lane)):
            self.patch.setenv(f"AGENTIHOOKS_{key}", value)
        return progress_email.may_send(self.store)

    def cron(self, master: bool) -> str:
        cron = next(row for row in seat_crons.CRONS if row.master is master)
        owner, seat = (seat_crons.SAFETY_OWNER, FRONT) if master else (seat_crons.OWNER, BESIDE)
        inbox, on = InboxStore(self.store.redis), seat_crons.document(self.store, self.slug)
        before = {item.id for name in (FRONT, BESIDE) for item in inbox.open_items(name)}
        slot, expression = InboxSlot(seat), cron.expression
        made = commands.add_cron(on, owner, slot, cron.name, expression=expression, now=self.now / 1000)
        seat_crons.fire(self.store, self.slug, made["due"] + 1)
        fired = [item for name in (FRONT, BESIDE) for item in inbox.open_items(name) if item.id not in before]
        assert fired, cron.name
        return self.holder(fired[0].id)

    def carriers(self) -> dict[str, list[str]]:
        """The live agents each front door duty belongs to now."""
        inbox, live = InboxStore(self.store.redis, keep_seat=True), sorted(self.live)
        mail = self.holder(inbox.send("operator", FRONT, "how far along").id)
        found = (
            [name for name in live if self.chats(name)],
            [name for name in live if self.mails(name)],
            [name for name in live if inbox.front_door_of(name)[1]],
            [mail],
            [self.cron(True)],
            [self.cron(False)],
        )
        return {duty: [name for name in names if name] for duty, names in zip(DUTIES, found, strict=True)}


@pytest.fixture
def replay(setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Replay:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    todays_hives(setup)
    return Replay(setup, monkeypatch, tmp_path)


@pytest.mark.feature("front-door-on-automation")
def test_every_duty_of_the_front_door_passes_to_a_master_started_on_the_automation_machine(replay: Replay) -> None:
    store, slug = replay.store, replay.slug
    before = replay.carriers()
    inbox = InboxStore(store.redis, keep_seat=True)
    waiting = inbox.send("engineer", BESIDE, "finish the pending slave job")
    cron = next(row for row in seat_crons.CRONS if row.name == "progress-email")
    email = commands.add_cron(
        seat_crons.document(store, slug),
        seat_crons.OWNER,
        InboxSlot(BESIDE),
        cron.prompt,
        expression=seat_crons.EMAIL_CHECK,
        now=replay.now / 1000,
    )
    replay.silence()
    during = replay.carriers()
    moved = master_move.fail_over(slug, store.config(slug), store, replay.runtime, replay.now)
    pinned = (master_move.pending(store, slug) or {})["to"]
    fenced = master_move.superseded(store, slug, replay.front.name)
    said = replay.start()
    print(json.dumps({"before": before, "during": during, "moved": moved, "pinned": pinned, "said": said}, indent=1))
    assert (pinned, fenced) == ("automation", True)

    successor = replay.successor()
    assert successor is not None, said
    assert (successor.seat, successor.hive, successor.route_kind) == (FRONT, "automation", "master-login")
    assert replay.holder(waiting.id) == successor.name
    seat_crons.fire(store, slug, email["due"] + 1)
    checks = [item for item in inbox.open_items(FRONT) if item.text == cron.prompt]
    assert len(checks) == 1
    assert replay.holder(checks[0].id) == successor.name
    after = replay.carriers()
    registry.beat(store.redis, "root", {"heartbeat_at": replay.now})
    seat_crons.fire(store, slug, email["due"] + 1)
    assert len([item for item in inbox.open_items(FRONT) if item.text == cron.prompt]) == 1
    assert not replay.mails(replay.slave.name)
    assert set(store.redis.hgetall(master_move.fenced("root"))) >= {
        replay.front.execution_id,
        replay.slave.execution_id,
    }
    assert master_move.fail_over(slug, store.config(slug), store, replay.runtime, replay.now) == []
    assert [agent.name for agent in store.agents(slug) if agent.lane == MASTER and agent.state != "finished"] == [
        successor.name
    ]
    old, beside, new = replay.front.name, replay.slave.name, successor.name
    assert before == {
        "page chat": [old],
        "progress email": sorted([old, beside]),
        "operator answers": [old],
        "seat mail": [old],
        "master cron": [old],
        "slave cron": [beside],
    }
    assert during == {duty: [] for duty in DUTIES}
    assert after == {duty: [new] for duty in DUTIES}
    assert stand_in.acting_seat(store.redis, slug) == FRONT


@pytest.mark.feature("front-door-on-automation")
@pytest.mark.parametrize("heartbeat", ["fresh", "unknown", "within grace"])
def test_a_slow_slave_keeps_its_seat_without_proven_machine_loss(replay: Replay, heartbeat: str) -> None:
    store, slug = replay.store, replay.slug
    at = {"fresh": replay.now, "unknown": 0, "within grace": replay.now - MINUTE}[heartbeat]
    registry.beat(store.redis, "root", {"heartbeat_at": at})
    replay.live -= {replay.front.name, replay.slave.name}
    inbox = InboxStore(store.redis, keep_seat=True)
    waiting = inbox.send("engineer", BESIDE, "keep this pending slave job")

    assert master_move.fail_over(slug, store.config(slug), store, replay.runtime, replay.now) == []
    replay.clear_lost(0)

    assert store.seats.occupant(BESIDE).occupant == replay.slave.name
    assert any(agent.name == replay.slave.name for agent in store.agents(slug))
    kept = inbox.find(waiting.id, "test")
    assert kept is not None and kept.address == BESIDE
    assert store.redis.hgetall(master_move.fenced("root")) == {}


@pytest.fixture
def without_workstation(setup: SimpleNamespace) -> SimpleNamespace:
    from scripts.swarm.profile_choice import ProfileDecision

    todays_hives(setup)
    registry.beat(setup.store.redis, "root", {"heartbeat_at": lease.now_ms(setup.store) - SILENT_MS})
    setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    return setup


def reserve(setup: SimpleNamespace, lane: str, seat: str) -> str:
    task = {"id": "master", "seat": FRONT, "controller_epoch": setup.held.epoch, "hive": "automation"}
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection), selected
    name = setup.store.next_name(setup.config.slug, lane)
    return setup.launcher.reserve_room(
        SpawnRequest(setup.config, lane, name, {**task, "id": lane, "seat": seat}), selected
    )


@pytest.mark.feature("front-door-on-automation")
@pytest.mark.parametrize(
    "lane,seat",
    [
        ("eng", "eng-1@fixture"),
        ("expert", "expert@fixture"),
        ("slave", BESIDE),
        ("master", "master-2@fixture"),
        ("master", ""),
    ],
)
def test_a_hive_with_no_worker_places_still_refuses_every_other_agent(
    without_workstation: SimpleNamespace, lane: str, seat: str
) -> None:
    assert reserve(without_workstation, lane, seat)
    assert admission.pending(without_workstation.store.redis, "automation") == 0


@pytest.mark.feature("front-door-on-automation")
@pytest.mark.parametrize("changes,reason", [({"available_mb": 100}, "ram"), ({"load5": 400.0}, "cpu")])
def test_a_hive_with_no_memory_or_processor_left_still_refuses_the_front_door(
    without_workstation: SimpleNamespace, changes: dict[str, Any], reason: str
) -> None:
    measured(without_workstation, "automation", **changes)
    assert reason in reserve(without_workstation, "master", FRONT)


@pytest.mark.feature("front-door-on-automation")
def test_the_fresh_check_passes_and_fails_once_the_front_door_is_capped_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered import front_door_on_automation as live
    from scripts.swarm import readiness

    assert live.check()
    monkeypatch.setattr(readiness, "ROOT", live.HIVE)
    assert not live.check()


@pytest.mark.feature("front-door-on-automation")
def test_the_fresh_check_fails_once_a_numbered_master_passes_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered import front_door_on_automation as live

    monkeypatch.setattr(front_door, "holds", lambda _slug, _seat: True)
    assert not live.check()


def succeeds_itself(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, lane: str, seat: str, hive: str, **reading: Any
) -> None:
    """An agent seated on the hive starts its own successor there, as far as the admission of that start."""
    from scripts import launch_admission, seat_priority
    from scripts.swarm import local_slots

    todays_hives(setup)
    registry.update(setup.store.redis, hive, ["max-agents=0"])
    now, slug = lease.now_ms(setup.store), setup.config.slug
    figures = {"cpus": 4, "load5": 0.1, "available_mb": 5203, "total_mb": 8192, "measured_at": now, **reading}
    monkeypatch.setattr(headroom, "measure", lambda *_args, **_kw: figures)
    old, new = setup.store.next_name(slug, lane), setup.store.next_name(slug, lane)
    seated = AgentRecord(old, lane, lane, seat=seat, hive=hive, state="working", started_at=now)
    setup.store.start_execution(slug, seated)
    setup.store.seats.occupy(seat, old, now)
    scope = launch_admission.Scope(hive, slug, lane, new, old)
    identity = seat_priority.Request(f"{slug}/{new}", lane, "", hive)
    request = local_slots.Successor(hive, slug, new, 2**31, old, priority=identity)
    launch_admission._admit(setup.store, scope, request, [], dry_run=True)


@pytest.mark.feature("front-door-on-automation")
def test_a_front_door_on_the_automation_machine_starts_its_own_successor_there(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    succeeds_itself(setup, monkeypatch, "master", FRONT, "automation")


@pytest.mark.feature("front-door-on-automation")
@pytest.mark.parametrize(
    "lane,seat,hive,reading",
    [
        ("slave", BESIDE, "automation", {}),
        ("master", "master-2@fixture", "automation", {}),
        ("master", FRONT, "root", {}),
        ("master", FRONT, "automation", {"available_mb": 100}),
        ("master", FRONT, "automation", {"load5": 400.0}),
    ],
    ids=["slave", "numbered-master", "workstation", "memory", "processor"],
)
def test_a_successor_start_stays_refused_for_every_other_agent_and_a_full_machine(
    setup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    lane: str,
    seat: str,
    hive: str,
    reading: dict[str, Any],
) -> None:
    with pytest.raises(RuntimeError, match="hive room cap"):
        succeeds_itself(setup, monkeypatch, lane, seat, hive, **reading)
