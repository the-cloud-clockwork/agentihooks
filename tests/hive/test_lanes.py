import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hive import lanes, spoke
from scripts.hub import slots
from scripts.swarm import capacity
from scripts.swarm_v2.runtime.base import Outcome, Status


def offer(task: str = "t1", lane: str = "eng", generation: int = 2, **pin: str) -> Envelope:
    data = {"lane": lane, "generation": generation, "quota": {}, **pin}
    return Envelope(
        f"ready:rig:{task}:{generation}", "task.ready", "rig", "task", task, generation, 9, "readiness", data
    )


class Hub:
    def __init__(self, admitted):
        self.admitted, self.seen = admitted, []

    def admit(self, slug, request):
        self.seen.append(("admit", slug, request))
        return self.admitted

    def reopen(self, slug, request):
        self.seen.append(("reopen", slug, request))
        return True

    def failed(self, slug, request):
        self.seen.append(("failed", slug, request))
        return True

    def launched(self, slug, request):
        self.seen.append(("launched", slug, request))
        return True


@pytest.fixture
def hub():
    bus = open_bus(BusConfig(scoped=True))
    admitted = {
        "hive": "hive-a",
        "name": "eng@rig-0001",
        "task": {
            "id": "t1",
            "seat": "eng-1@rig",
            "execution_id": "x1",
            "execution_generation": 1,
            "claim_generation": 2,
        },
    }
    served = Hub(admitted)
    slots.serve(bus, admitter=served)
    yield SimpleNamespace(bus=bus, hub=served, admitted=admitted)
    bus.close()


def test_lane_work_asks_the_hub_to_admit_it_and_spawns_the_admitted_task(hub):
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig("rig", "/repo", 1, 1)
    configs = Mock(return_value=config)
    request = lanes.LaneTasks(hub.bus, "hive-a", configs).request(offer())

    assert hub.hub.seen == [
        ("admit", "rig", {"op": "admit", "hive": "hive-a", "task": "t1", "lane": "eng", "generation": 2})
    ]
    configs.assert_called_once_with("rig")
    assert (request.config, request.lane, request.name, request.task) == (
        config,
        "eng",
        "eng@rig-0001",
        hub.admitted["task"],
    )


def test_an_offer_the_hub_withdraws_spawns_nothing(hub):
    hub.hub.admitted = None
    configs = Mock()
    assert lanes.LaneTasks(hub.bus, "hive-a", configs).request(offer()) is None
    configs.assert_not_called()


@pytest.mark.feature("hub-admission-hive-max-agents")
def test_an_offer_the_hub_holds_at_max_agents_raises_held_and_spawns_nothing(hub: SimpleNamespace) -> None:
    from scripts.hive import admission

    hub.hub.admitted = {"held": "2 of 2 agents on the hive"}
    configs = Mock()
    with pytest.raises(admission.Held, match="2 of 2 agents on the hive"):
        lanes.LaneTasks(hub.bus, "hive-a", configs).request(offer())
    configs.assert_not_called()


@pytest.mark.feature("hub-admission-late-answer-keeps-claim")
def test_an_admit_ask_the_hub_never_answers_raises_unanswered_and_spawns_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import admission

    monkeypatch.setattr(lanes, "REPEAT_S", 0.0)
    bus = open_bus(BusConfig(scoped=True))
    configs = Mock()
    try:
        with pytest.raises(admission.Unanswered, match="^no responders for 'slots.rig.hive-a'$"):
            lanes.LaneTasks(bus, "hive-a", configs).request(offer())
    finally:
        bus.close()
    configs.assert_not_called()


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_a_held_answer_naming_the_hives_own_admission_in_progress_raises_unanswered(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import admission

    monkeypatch.setattr(lanes, "REPEAT_S", 0.0)
    hub.hub.admitted = {"held": admission.ADMITTING}
    configs = Mock()

    with pytest.raises(admission.Unanswered) as raised:
        lanes.LaneTasks(hub.bus, "hive-a", configs).request(offer())

    assert str(raised.value) == admission.ADMITTING
    assert not isinstance(raised.value, admission.Held)
    configs.assert_not_called()


def test_dead_lane_work_asks_the_hub_to_reopen_its_task(hub):
    lanes.LaneTasks(hub.bus, "hive-a", Mock()).reopen(offer(lane="plan"))
    assert hub.hub.seen == [
        ("reopen", "rig", {"op": "reopen", "hive": "hive-a", "task": "t1", "lane": "plan", "generation": 2})
    ]


def test_a_dead_lettered_offer_asks_the_hub_to_reopen_its_task_as_dead(hub: SimpleNamespace) -> None:
    lanes.LaneTasks(hub.bus, "hive-a", Mock()).dead_lettered(offer(lane="ci"))
    assert hub.hub.seen == [
        (
            "reopen",
            "rig",
            {"op": "reopen", "hive": "hive-a", "task": "t1", "lane": "ci", "generation": 2, "dead": True},
        )
    ]


def test_a_launch_failed_on_a_harness_is_reported_to_the_hub(hub):
    lanes.LaneTasks(hub.bus, "hive-a", Mock()).failed(offer(), "codex", "launch failed")
    assert hub.hub.seen == [
        (
            "failed",
            "rig",
            {
                "op": "failed",
                "hive": "hive-a",
                "task": "t1",
                "lane": "eng",
                "generation": 2,
                "harness": "codex",
                "reason": "launch failed",
            },
        )
    ]


@pytest.mark.feature("events-launch-decision-record")
def test_a_launch_is_reported_to_the_hub_with_its_harness_profile_and_account(hub):
    placed = SimpleNamespace(
        pane_id="pane-1", harness="codex", account="work", profile="engineer", model="m", effort="e"
    )
    lanes.LaneTasks(hub.bus, "hive-a", Mock()).launched(offer(), placed)
    launch = {"harness": "codex", "profile": "engineer", "account": "work", "model": "m", "effort": "e"}
    assert hub.hub.seen == [
        (
            "launched",
            "rig",
            {"op": "launched", "hive": "hive-a", "task": "t1", "lane": "eng", "generation": 2, "launch": launch},
        )
    ]


@pytest.mark.feature("hive-launch-step-timing")
def test_the_total_of_a_launch_travels_in_the_one_launch_report(hub: SimpleNamespace) -> None:
    placed = SimpleNamespace(
        harness="codex",
        account="work",
        profile="engineer",
        model="m",
        effort="e",
        launch_timings={"claim_to_launch_ms": 935},
    )

    lanes.LaneTasks(hub.bus, "hive-a", Mock()).launched(offer(), placed)

    [(op, _, request)] = hub.hub.seen
    assert (op, request["launch"]["launch_timings"]) == ("launched", {"claim_to_launch_ms": 935})


@pytest.mark.feature("hive-launch-step-timing")
def test_the_admission_of_a_lane_offer_names_its_steps_and_asks_the_hub_once(hub: SimpleNamespace) -> None:
    from scripts.hive import launch_steps
    from scripts.swarm.store import SwarmConfig

    steps = launch_steps.Steps()
    with launch_steps.on(steps):
        lanes.LaneTasks(hub.bus, "hive-a", Mock(return_value=SwarmConfig("rig", "/repo", 1, 1))).request(offer())

    assert list(steps.marks) == ["admit", "config", "workspace", "serena", "mcp"]
    assert [op for op, *_ in hub.hub.seen] == ["admit"]


@pytest.mark.parametrize(
    ("excluded", "taken"),
    [
        (None, ("eng", "ci", "review", "plan")),
        ("", ("eng", "ci", "review", "plan")),
        ("master", ("eng", "ci", "review", "plan")),
        ("master,ci", ("eng", "review", "plan")),
        ("eng,ci,plan", ("review",)),
        ("eng,ci,review,plan", ()),
    ],
)
def test_a_hive_runs_every_lane_spoke_it_does_not_exclude(excluded, taken):
    assert lanes.lanes(excluded) == taken


def configs(engines):
    from scripts.swarm.store import SwarmConfig

    return SimpleNamespace(
        slugs=lambda: list(engines),
        config=lambda slug: SwarmConfig(slug, "/repo", 1, 1, max_review=1, engine=engines[slug]),
        agents=lambda _slug: [],
    )


def test_lane_spokes_run_per_events_swarm_and_lane_and_are_kept_across_passes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import readable_swarms

    monkeypatch.setattr(readable_swarms, "_LEFT_OUT", set())
    engines = {"a": "events", "legacy": "legacy", "b": "events"}
    store, bus, runtime, held = configs(engines), Mock(), Mock(), {}
    bus.for_swarm.return_value = bus

    first = lanes.spokes(store, bus, runtime, "hive-a", ("eng", "ci"), held)

    assert [(s.config.swarm.slug, s.config.lane, s.config.hive) for s in first] == [
        ("a", "eng", "hive-a"),
        ("a", "ci", "hive-a"),
        ("b", "eng", "hive-a"),
        ("b", "ci", "hive-a"),
    ]
    assert all(s.runtime is runtime and isinstance(s.tasks, lanes.LaneTasks) and s.view() is None for s in first)
    logged = capsys.readouterr().err.splitlines()
    assert logged == [
        "swarm legacy left out, its settings cannot be read (SwarmError: engine must be events)",
        "hive spoke for swarm a lane eng takes swarm.a.ready.eng",
        "hive spoke for swarm a lane ci takes swarm.a.ready.ci",
        "hive spoke for swarm b lane eng takes swarm.b.ready.eng",
        "hive spoke for swarm b lane ci takes swarm.b.ready.ci",
    ]
    del engines["a"]
    engines["legacy"] = "events"
    second = lanes.spokes(store, bus, runtime, "hive-a", ("eng", "ci"), held)
    assert second[2:] == first[2:]
    assert [(s.config.swarm.slug, s.config.lane) for s in second] == [
        ("legacy", "eng"),
        ("legacy", "ci"),
        ("b", "eng"),
        ("b", "ci"),
    ]
    assert len(capsys.readouterr().err.splitlines()) == 2


def test_a_lane_spoke_takes_an_offer_without_a_ledger_read_and_spawns_what_the_hub_admitted(hub, monkeypatch):
    from scripts.swarm import readiness

    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    monkeypatch.setattr(readiness.Source, "snapshot", Mock(side_effect=AssertionError("a hive reads no ledger")))
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())
    runtime = Mock()
    placed = SimpleNamespace(
        pane_id="pane-1",
        harness="claude",
        account="slot-a",
        profile="engineer",
        model="opus",
        effort="high",
        launched_at=0,
    )
    runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    store = configs({"rig": "events"})

    assert lanes.run_once(store, hub.bus, runtime, "hive-a", ("eng",), 0, {}) == ["started"]
    launch = {"harness": "claude", "profile": "engineer", "account": "slot-a", "model": "opus", "effort": "high"}
    assert hub.hub.seen[-1] == (
        "launched",
        "rig",
        {"op": "launched", "hive": "hive-a", "task": "t1", "lane": "eng", "generation": 2, "launch": launch},
    )
    [request] = [call.args[0] for call in runtime.spawn.call_args_list]
    assert (request.lane, request.name, request.task["execution_id"]) == ("eng", "eng@rig-0001", "x1")
    claim = hub.bus.for_swarm("rig").state("spoke-work").get(spoke.claim_key(offer()))
    assert json.loads(claim.value)["state"] == "started"


@pytest.mark.feature("hub-admission-claim-context")
def test_a_lane_spoke_writes_the_carried_work_folder_on_its_own_hive_before_the_spawn(hub, monkeypatch):
    from scripts.hive import orders
    from scripts.swarm_ledger import ledger_workspace

    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    seeds = {"steering.md": "# t1: steer\n", "progress.md": "- earlier step\n"}
    hub.admitted["task"].update(workspace=ledger_workspace.portable("rig", "t1"), **{orders.SEEDS: seeds})
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())
    folder = ledger_workspace.folder("rig", "t1")
    written: dict[str, str] = {}
    runtime = Mock()

    def spawn(request):
        written.update({name: (folder / name).read_text(encoding="utf-8") for name in seeds})
        placed = SimpleNamespace(
            pane_id="pane-1",
            harness="claude",
            account="slot-a",
            profile="engineer",
            model="opus",
            effort="high",
            launched_at=0,
        )
        return Outcome("spawn", Status.OK, "local", placed)

    runtime.spawn.side_effect = spawn

    assert lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {}) == ["started"]
    [request] = [call.args[0] for call in runtime.spawn.call_args_list]
    assert request.task["workspace"] == str(folder)
    assert written == seeds


@pytest.mark.feature("hive-spoke-launch-waits-for-serena-router")
def test_a_lane_spoke_launches_no_agent_while_the_serena_router_does_not_come_up(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import serena_router_daemon

    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    monkeypatch.setattr(serena_router_daemon, "ensure", lambda: False)
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())
    runtime = Mock()

    assert lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {}) == ["retry"]

    runtime.spawn.assert_not_called()
    assert [ask for ask, _, _ in hub.hub.seen] == ["admit", "reopen"]
    claim = hub.bus.for_swarm("rig").state("spoke-work").get(spoke.claim_key(offer()))
    assert json.loads(claim.value) == {"state": "ready"}
    assert "hive spoke for swarm rig lane eng poll failed (RuntimeError: spawn unavailable: serena)" in (
        capsys.readouterr().err
    )


@pytest.mark.feature("hive-spoke-launch-waits-for-serena-router")
def test_a_lane_spoke_ensures_the_serena_router_before_it_spawns_the_admitted_agent(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import serena_router_daemon

    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    calls: list[str] = []
    placed = SimpleNamespace(
        pane_id="pane-1",
        harness="claude",
        account="slot-a",
        profile="engineer",
        model="opus",
        effort="high",
        launched_at=0,
    )

    def ensure() -> bool:
        calls.append("router")
        return True

    def spawn(request: object) -> Outcome:
        calls.append("spawn")
        return Outcome("spawn", Status.OK, "local", placed)

    monkeypatch.setattr(serena_router_daemon, "ensure", ensure)
    runtime = Mock()
    runtime.spawn.side_effect = spawn
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())

    assert lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {}) == ["started"]

    assert calls == ["router", "spawn"]


@pytest.mark.feature("mcp-daemon-launch-kick")
@pytest.mark.parametrize("up", [True, False])
def test_a_lane_spoke_kicks_the_tool_server_before_it_spawns_and_spawns_without_it(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, up: bool
) -> None:
    from scripts import mcp_daemon

    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    calls: list[str] = []

    def ensure() -> bool:
        calls.append("tools")
        return up

    def spawn(request: object) -> Outcome:
        calls.append("spawn")
        return Outcome("spawn", Status.UNAVAILABLE, "local")

    monkeypatch.setattr(mcp_daemon, "ensure", ensure)
    runtime = Mock()
    runtime.spawn.side_effect = spawn
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())

    lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {})

    assert calls == ["tools", "spawn"]


def test_an_admitted_task_with_no_work_folder_is_spawned_unchanged(hub):
    from scripts.swarm.store import SwarmConfig

    request = lanes.LaneTasks(hub.bus, "hive-a", lambda slug: SwarmConfig("rig", "/repo", 1, 1)).request(offer())

    assert request is not None
    assert request.task == hub.admitted["task"]


@pytest.mark.feature("root-hive-lane-spokes")
@pytest.mark.parametrize(("hive", "taken"), [("root", True), ("hive-a", False)])
def test_only_the_root_hive_lane_spoke_takes_an_offer_pinned_to_it(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, hive: str, taken: bool
) -> None:
    pinned = offer(hive="root")
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 32, "load5": 0})
    hub.bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(pinned)
    runtime = Mock()
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        SimpleNamespace(pane_id="pane-1", harness="claude", account="slot-a", launched_at=0),
    )

    polled = lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, hive, ("eng",), 0, {})

    assert ("started" in polled) is taken
    assert runtime.spawn.called is taken


@pytest.mark.feature("root-hive-lane-spokes")
def test_a_draining_hive_beats_presence_on_every_events_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import presence

    bus = open_bus(BusConfig(scoped=True))
    monkeypatch.setattr(presence, "now_ms", lambda: 1_000)

    lanes.beat(configs({"a": "events", "legacy": "legacy"}), bus, "root")

    entry = bus.for_swarm("a").state(presence.BUCKET).get("root")
    assert entry is not None
    assert json.loads(entry.value) == {"heartbeat_ms": 1_000, "expires_ms": 1_000 + presence.TTL_MS}
    assert bus.for_swarm("legacy").state(presence.BUCKET).get("root") is None
    bus.close()


@pytest.mark.feature("hive-set-drain-stops-lane-spokes")
@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"draining": "yes", "members": {"pod-a": {"draining": "no"}}}, True),
        ({"draining": "yes"}, True),
        ({"draining": "no", "members": {"pod-a": {"draining": "yes"}}}, True),
        ({"draining": "no", "members": {"pod-a": {"draining": "no"}, "pod-b": {"draining": "yes"}}}, False),
        ({"draining": "no"}, False),
        (None, False),
    ],
)
def test_a_hive_drained_as_a_whole_or_by_this_pods_member_takes_no_new_agents(
    monkeypatch: pytest.MonkeyPatch, record: dict[str, object] | None, expected: bool
) -> None:
    from scripts.hive import registry

    shown: list[tuple[object, str]] = []
    monkeypatch.setattr(registry, "show", lambda client, hive: shown.append((client, hive)) or record)
    monkeypatch.setattr(registry, "member_name", lambda: "pod-a")

    assert lanes.draining(SimpleNamespace(redis="redis"), "hive-a") is expected
    assert shown == [("redis", "hive-a")]


@pytest.mark.feature("hive-set-drain-stops-lane-spokes")
def test_a_store_without_redis_reads_no_hive_record_and_is_not_draining(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import registry

    shown: list[tuple[object, str]] = []
    monkeypatch.setattr(registry, "show", lambda client, hive: shown.append((client, hive)) or {"draining": "yes"})

    assert lanes.draining(SimpleNamespace(), "hive-a") is False
    assert shown == []


@pytest.mark.feature("hive-set-drain-stops-lane-spokes")
def test_the_lane_loop_beats_and_polls_no_spoke_on_a_hive_drained_with_hive_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import registry

    drained = {"draining": "yes", "members": {"pod-a": {"draining": "no"}}}
    monkeypatch.setattr(registry, "show", lambda client, hive: drained)
    monkeypatch.setattr(registry, "member_name", lambda: "pod-a")
    monkeypatch.setattr(lanes, "stop_once", lambda *args: [])
    beats: list[tuple[object, ...]] = []
    polls: list[tuple[object, ...]] = []
    waits: list[float] = []
    monkeypatch.setattr(lanes, "beat", lambda *args: beats.append(args))
    monkeypatch.setattr(lanes, "run_once", lambda *args: polls.append(args) or [])
    store = SimpleNamespace(redis="redis")

    lanes.run(store, "bus", "runtime", "hive-a", ("ci",), waits.append, passes=range(1))

    assert beats == [(store, "bus", "hive-a")]
    assert polls == []
    assert waits == [lanes.IDLE_S]


@pytest.mark.feature("hive-set-drain-stops-lane-spokes")
def test_the_lane_loop_polls_its_spokes_while_only_another_pods_member_drains(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import registry

    serving = {"draining": "no", "members": {"pod-a": {"draining": "no"}, "pod-b": {"draining": "yes"}}}
    monkeypatch.setattr(registry, "show", lambda client, hive: serving)
    monkeypatch.setattr(registry, "member_name", lambda: "pod-a")
    monkeypatch.setattr(lanes, "stop_once", lambda *args: [])
    beats: list[tuple[object, ...]] = []
    polls: list[tuple[object, ...]] = []
    waits: list[float] = []
    monkeypatch.setattr(lanes, "beat", lambda *args: beats.append(args))
    monkeypatch.setattr(lanes, "run_once", lambda *args: polls.append(args) or ["empty"])
    store = SimpleNamespace(redis="redis")

    lanes.run(store, "bus", "runtime", "hive-a", ("ci",), waits.append, passes=range(1))

    assert beats == []
    assert [args[:6] for args in polls] == [(store, "bus", "runtime", "hive-a", ("ci",), lanes.TAKE_MS)]
    assert waits == [lanes.IDLE_S]


def test_a_hive_event_launch_resolves_the_origin_to_its_own_checkout(hub, tmp_path, monkeypatch):
    from scripts.hive.daemon import local_checkout
    from scripts.swarm.store import SwarmConfig

    root = tmp_path / "hive-repos"
    checkout = root / "project"
    git = checkout / ".git"
    git.mkdir(parents=True)
    (git / "config").write_text('[remote "origin"]\n\turl = https://github.com/team/project.git\n')
    monkeypatch.setenv("HIVE_REPO_ROOT", str(root))
    missing = tmp_path / "workstation-only"
    config = SwarmConfig("rig", str(missing), 1, 1, repo_origin="github.com/team/project")

    request = lanes.LaneTasks(hub.bus, "hive-a", lambda slug: config).request(offer())

    assert request.config.repo == "github.com/team/project"
    assert local_checkout(request.config.repo) == str(checkout)
    assert config.repo == str(missing)
    assert (request.lane, request.name, request.task) == ("eng", "eng@rig-0001", hub.admitted["task"])


def test_the_lane_loop_waits_only_after_a_pass_with_nothing_started(monkeypatch):
    outcomes = iter([["empty"], ["started", "held"], []])
    seen = []
    monkeypatch.setattr(lanes, "run_once", lambda *args: seen.append(args) or next(outcomes))
    monkeypatch.setattr(lanes, "stop_once", lambda *args: [])
    waits = []

    lanes.run("store", "bus", "runtime", "hive", ("eng",), waits.append, passes=range(3))

    assert waits == [lanes.IDLE_S, lanes.IDLE_S]
    assert [args[:6] for args in seen] == [("store", "bus", "runtime", "hive", ("eng",), lanes.TAKE_MS)] * 3
    assert seen[0][6] == {}
    assert seen[0][6] is seen[2][6]


def test_each_lane_pass_polls_every_spoke_with_the_given_timeout(monkeypatch):
    polled = [Mock(**{"poll.return_value": "empty"}), Mock(**{"poll.return_value": "started"})]
    monkeypatch.setattr(lanes, "spokes", lambda *args: polled)

    assert lanes.run_once("store", "bus", "runtime", "hive", ("eng",), 17, {}) == ["empty", "started"]
    assert [spoke.poll.call_args.args for spoke in polled] == [(17,), (17,)]


class Circulating:
    """A lane queue that puts each handed back offer straight back at its tail, the way a NATS release copy returns
    to the stream, and fails a take that polls past its budget instead of hanging."""

    def __init__(self, *events: Envelope, budget: int = 20) -> None:
        self.waiting = [SimpleNamespace(event=event, attempt=1, term=Mock()) for event in events]
        self.taken: list[str] = []
        self.polls = 0
        self.budget = budget

    def take(self, timeout_ms: int) -> SimpleNamespace | None:
        self.polls += 1
        if self.polls > self.budget:
            raise AssertionError(f"the lane take polled {self.polls} times without ending")
        if not self.waiting:
            return None
        delivery = self.waiting.pop(0)
        self.taken.append(delivery.event.key)
        return delivery

    def release(self, delivery: SimpleNamespace, delay_ms: int) -> None:
        self.waiting.append(delivery)


def lane_spokes(
    rows: list[capacity.Account], queues: dict[str, Circulating]
) -> tuple[Any, Mock, dict[tuple[str, str], spoke.Spoke]]:
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig("rig", "/repo", 1, 1, engine="events")
    store = SimpleNamespace(slugs=lambda: ["rig"], config=lambda _slug: config)
    bus = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.side_effect = lambda name, _policy: queues[name.rsplit(".", 1)[-1]]
    held = {
        ("rig", lane): spoke.Spoke(
            spoke.SpokeConfig(config, lane, "hive-a", accounts=lambda *_args, **_kwargs: list(rows)),
            bus,
            Mock(),
            Mock(),
            lambda: {"cpus": 32, "load5": 0, "available_mb": 60_000},
            view=cast(Any, lambda: None),
        )
        for lane in queues
    }
    return store, bus, held


@pytest.mark.feature("ready-take-unfit-lane-bound")
def test_a_hive_with_room_and_no_free_account_takes_no_offer_and_opens_no_lane_queue() -> None:
    rows = [
        capacity.Account("claude", "claude-a", "OPEN", 3, None, 90, 3),
        capacity.Account("codex", "codex-a", "OPEN", 6, None, 90, 6),
    ]
    queues = {"review": Circulating(offer("r1", "review")), "eng": Circulating(offer("e1"))}
    store, bus, held = lane_spokes(rows, queues)

    assert lanes.run_once(store, bus, Mock(), "hive-a", ("review", "eng"), 1_000, held) == ["held", "held"]
    assert [(queue.polls, queue.taken) for queue in queues.values()] == [(0, []), (0, [])]


@pytest.mark.feature("ready-take-unfit-lane-bound")
def test_a_lane_whose_offers_fit_no_free_account_releases_them_and_the_next_lane_is_polled() -> None:
    rows = [
        capacity.Account("claude", "claude-a", "OPEN", 3, None, 90, 3),
        capacity.Account("codex", "codex-a", "OPEN", 0, None, 90, 6),
    ]
    review = offer("r1", "review")
    review = replace(review, data={**review.data, "quota": {"requires_harness": "claude"}})
    queues = {"review": Circulating(review), "eng": Circulating()}
    store, bus, held = lane_spokes(rows, queues)

    assert lanes.run_once(store, bus, Mock(), "hive-a", ("review", "eng"), 1_000, held) == ["held", "empty"]
    assert (queues["review"].taken, queues["eng"].polls) == (["r1", "r1"], 1)
    assert [delivery.event.key for delivery in queues["review"].waiting] == ["r1"]


@pytest.mark.feature("kept-lane-spoke-reads-lane-settings")
@pytest.mark.parametrize("rebuilt", [True, False])
def test_a_lane_spoke_takes_a_refused_offer_once_its_lane_may_run_an_open_harness(
    monkeypatch: pytest.MonkeyPatch, hub: SimpleNamespace, rebuilt: bool
) -> None:
    from scripts.swarm import offer_quota
    from scripts.swarm.store import SwarmConfig

    rows = [
        capacity.Account("claude", "claude-a", "OPEN", 0, None, 97, 3),
        capacity.Account("codex", "codex-a", "CLOSED", 0, None, 4, 0),
    ]
    monkeypatch.setattr(offer_quota, "accounts", lambda *_args, **_kwargs: list(rows))
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda _self: {"cpus": 32, "load5": 0, "available_mb": 60_000})
    clock = SimpleNamespace(now=1_000)
    bus = open_bus(BusConfig(scoped=True), clock=lambda: clock.now)
    slots.serve(cast(Any, bus), admitter=cast(Any, hub.hub))
    lane = {"agent": "codex"}
    store = SimpleNamespace(
        slugs=lambda: ["rig"],
        config=lambda slug: SwarmConfig(slug, "/repo", 1, 1, engine="events", lanes={"eng": dict(lane)}),
        agents=lambda _slug: [],
    )
    runtime, held = Mock(), dict[tuple[str, str], spoke.Spoke]()
    runtime.spawn.return_value = Outcome(
        "spawn", Status.OK, "local", SimpleNamespace(pane_id="p", harness="claude", account="claude-a", launched_at=0)
    )
    bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(offer())

    assert lanes.run_once(store, bus, runtime, "hive-a", ("eng",), 0, held) == ["held"]
    assert hub.hub.seen == []

    lane["agent"] = "auto"
    clock.now += 5_000
    if rebuilt:
        held.clear()
    assert lanes.run_once(store, bus, runtime, "hive-a", ("eng",), 0, held) == ["started"]
    assert hub.hub.seen[0][0] == "admit"
    bus.close()


@pytest.mark.feature("idle-lane-spoke-names-its-reason")
def test_a_lane_spoke_logs_a_new_reason_for_taking_no_offer_once_with_the_harness_it_may_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    closed = capacity.Account("claude", "claude-a", "CLOSED", 0, None, 4, 0)
    rows = [closed]
    queues = {"eng": Circulating(replace(offer(), data={**offer().data, "quota": {"requires_harness": "claude"}}))}
    store, bus, held = lane_spokes(rows, queues)
    kept = held["rig", "eng"]
    told = "hive spoke for swarm rig lane eng, which may run any harness, takes no offer: "

    def lines() -> list[str]:
        lanes.run_once(store, bus, Mock(), "hive-a", ("eng",), 0, held)
        return [line.removeprefix(told) for line in capsys.readouterr().err.splitlines()]

    assert [lines(), lines()] == [["no account is open"], []]
    rows.append(capacity.Account("codex", "codex-a", "OPEN", 0, None, 90, 6))
    assert [lines(), lines()] == [["no open account for the offer"], []]
    waiting, queues["eng"].waiting = queues["eng"].waiting, []
    assert lines() == []
    queues["eng"].waiting = waiting
    assert lines() == []
    kept.config = replace(kept.config, fit=lambda _event: False)
    assert [lines(), lines()] == [["the offer does not fit this hive now"], []]
    kept.measure = lambda: None
    assert [lines(), lines()] == [["no room (missing telemetry: no fresh headroom reading)"], []]


@pytest.mark.feature("kept-lane-spoke-reads-lane-settings")
@pytest.mark.parametrize("renewed", [True, False])
def test_the_kept_spoke_check_passes_only_while_kept_spokes_read_the_lane_settings(
    monkeypatch: pytest.MonkeyPatch, renewed: bool
) -> None:
    from scripts.feature_checks import kept_spoke_settings

    if not renewed:
        monkeypatch.setattr(lanes, "replace", lambda config, **_fields: config)

    assert kept_spoke_settings.read_each_pass() is renewed


@pytest.mark.feature("root-hive-lane-spokes")
@pytest.mark.parametrize(
    "deployment",
    [{}, {"AGENTIHOOKS_DEPLOYMENT": "local"}, {"AGENTIHOOKS_DEPLOYMENT": "distributed"}],
)
def test_lane_spokes_start_on_the_root_hive_outside_a_distributed_deployment(
    monkeypatch: pytest.MonkeyPatch, deployment: dict[str, str]
) -> None:
    started = []
    monkeypatch.setattr(lanes, "_serve", lambda environ: started.append(environ))
    monkeypatch.setattr(lanes, "_present", lambda environ, serving: None)
    claiming = Mock()
    monkeypatch.setattr(lanes.starts, "serve", claiming)
    environ = {**deployment, "AGENTIHOOKS_BUS": "nats", "HIVE_EXCLUDED": "master"}

    thread = lanes.serve(environ)
    thread.join(5)

    assert thread.daemon and thread.name == "lane-spokes"
    assert started == [environ]
    claiming.assert_called_once_with(environ)


@pytest.mark.feature("root-hive-lane-spokes")
@pytest.mark.parametrize("deployment", [{}, {"AGENTIHOOKS_DEPLOYMENT": "distributed"}])
@pytest.mark.parametrize("bus", [{}, {"AGENTIHOOKS_BUS": ""}, {"AGENTIHOOKS_BUS": "memory"}])
def test_a_hive_refuses_lane_spokes_on_the_memory_bus_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bus: dict[str, str],
    deployment: dict[str, str],
) -> None:
    started = []
    monkeypatch.setattr(lanes, "_serve", lambda environ: started.append(environ))

    assert lanes.serve({**deployment, **bus}) is None

    assert started == []
    assert capsys.readouterr().err == (
        "hive lane spokes refused: the memory bus never sees the hub's ready offers; "
        "a hive needs AGENTIHOOKS_BUS=nats and AGENTIHOOKS_BUS_URL\n"
    )


def present(monkeypatch: pytest.MonkeyPatch, store: object) -> list[Mock]:
    from scripts.events import factory
    from scripts.swarm import commands
    from scripts.swarm import store as swarm_store

    opened: list[Mock] = []

    def open_one(config: BusConfig) -> Mock:
        assert (config.backend, config.provision) == ("nats", False)
        opened.append(Mock())
        opened[-1].for_swarm.side_effect = lambda slug: slug
        return opened[-1]

    monkeypatch.setattr(factory, "open_bus", open_one)
    monkeypatch.setattr(swarm_store, "connect", lambda: store)
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    return opened


def passes(count: int) -> Any:
    return iter([True] * count + [False] * 3).__next__


def held_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The monotonic clock, which moves only when the test adds to the one value of the list."""
    clock = [1000.0]
    monkeypatch.setattr(lanes.time, "monotonic", lambda: clock[0])
    return clock


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_a_held_lane_loop_leaves_every_events_swarm_presence_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    from scripts.events import factory
    from scripts.hive import presence

    present(monkeypatch, configs({"a": "events", "legacy": "legacy", "b": "events"}))
    bus = open_bus(BusConfig(scoped=True))
    monkeypatch.setattr(factory, "open_bus", lambda config: bus)
    monkeypatch.setattr(presence, "BEAT_SECONDS", 0.01)
    release = threading.Event()
    monkeypatch.setattr(lanes, "_serve", lambda environ: release.wait(30))
    monkeypatch.setattr(lanes.starts, "serve", Mock())

    def beats(slug: str) -> int:
        entry = bus.for_swarm(slug).state(presence.BUCKET).get("hive-a")
        return entry.revision if entry else 0

    lane = lanes.serve({"AGENTIHOOKS_BUS": "nats"})
    assert lane is not None
    try:
        deadline = time.monotonic() + 10
        while min(beats("a"), beats("b")) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert min(beats("a"), beats("b")) >= 3
        assert beats("legacy") == 0
        assert lane.is_alive()
        [keeper] = [thread for thread in threading.enumerate() if thread.name == "hive-presence"]
        assert keeper.daemon
    finally:
        release.set()
        lane.join(10)
    keeper.join(10)
    assert not keeper.is_alive()


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_an_unread_swarm_list_keeps_the_beats_on_the_last_known_swarms(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import presence
    from scripts.swarm.store import Unreachable

    reads = iter([Unreachable("redis down"), ["a"], Unreachable("redis down"), ["a", "b"]])

    def slugs() -> list[str]:
        found = next(reads)
        if isinstance(found, Exception):
            raise found
        return found

    opened = present(monkeypatch, "store")
    monkeypatch.setattr(lanes.readiness, "Source", lambda store: SimpleNamespace(slugs=slugs))
    monkeypatch.setattr(presence, "now_ms", lambda: 7)
    beaten: list[tuple[object, str, int]] = []
    monkeypatch.setattr(presence, "beat", lambda *args: beaten.append(args))
    held_clock(monkeypatch)
    waits: list[float] = []

    lanes._present({"AGENTIHOOKS_BUS": "nats"}, passes(5), waits.append)

    assert beaten == [("a", "hive-a", 7), ("a", "hive-a", 7), ("a", "hive-a", 7), ("b", "hive-a", 7)]
    assert waits == [presence.BEAT_SECONDS] * 4
    assert [bus.close.call_count for bus in opened] == [1]
    kept = "hive presence kept its last swarms; the store read failed (redis down)\n"
    assert capsys.readouterr().err == kept * 2


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_the_presence_beats_cover_only_the_swarms_of_the_bus_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import presence

    present(monkeypatch, configs({"a": "events", "b": "events"}))
    configured = BusConfig(backend="nats", credentials="creds")
    monkeypatch.setattr(BusConfig, "from_environ", lambda environ: configured)
    granted = {"creds": frozenset({"b"})}
    monkeypatch.setattr(lanes, "scoped", lambda store, credentials: lanes.InScope(store, granted[credentials]))
    beaten: list[object] = []
    monkeypatch.setattr(presence, "beat", lambda bus, hive, at_ms: beaten.append(bus))

    lanes._present({"AGENTIHOOKS_BUS": "nats"}, passes(2), Mock())

    assert beaten == ["b"]


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_a_failed_beat_reopens_the_bus_and_beats_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import presence

    opened = present(monkeypatch, configs({"a": "events"}))
    results = iter([RuntimeError("nats down"), None])
    beaten: list[object] = []

    def beat(bus: object, hive: str, at_ms: int) -> None:
        beaten.append(bus)
        if error := next(results):
            raise error

    monkeypatch.setattr(presence, "beat", beat)
    held_clock(monkeypatch)
    waits: list[float] = []

    lanes._present({"AGENTIHOOKS_BUS": "nats"}, passes(4), waits.append)

    assert beaten == ["a", "a"]
    assert waits == [lanes.IDLE_S, presence.BEAT_SECONDS]
    assert [bus.close.call_count for bus in opened] == [1, 1]
    assert capsys.readouterr().err == "hive presence beats stopped (RuntimeError: nats down); starting again\n"


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_a_silent_beat_reaches_the_other_swarms_and_the_known_swarms_outlive_the_reopened_bus(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import presence
    from scripts.swarm import store as swarm_store
    from scripts.swarm.store import Unreachable

    known = configs({"a": "events", "b": "events"})
    opened = present(monkeypatch, known)
    beaten: list[tuple[int, object]] = []

    def connect() -> object:
        if beaten:
            raise Unreachable("no answer")
        return known

    def beat(bus: object, hive: str, at_ms: int) -> None:
        beaten.append((len(opened), bus))
        if len(beaten) == 3:
            clock[0] += 5
            raise TimeoutError

    clock = held_clock(monkeypatch)
    monkeypatch.setattr(swarm_store, "connect", connect)
    monkeypatch.setattr(presence, "beat", beat)
    waits: list[float] = []

    lanes._present({"AGENTIHOOKS_BUS": "nats"}, lambda: len(waits) < 3, waits.append)

    assert beaten == [(1, "a"), (1, "b"), (1, "a"), (1, "b"), (2, "a"), (2, "b")]
    assert waits == [presence.BEAT_SECONDS, presence.BEAT_SECONDS - 5, presence.BEAT_SECONDS]
    assert [bus.close.call_count for bus in opened] == [1, 1]
    [ended] = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hive presence beat ended")]
    assert "no answer for swarm a" in ended


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_a_hive_that_serves_no_lane_beats_no_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = present(monkeypatch, configs({"a": "events"}))

    lanes._present({"AGENTIHOOKS_BUS": "nats", "HIVE_EXCLUDED": ",".join(lanes.LANES)}, passes(3), Mock())

    assert opened == []


def test_a_failing_retry_wait_is_logged_and_the_loop_sleeps_and_starts_again(monkeypatch, capsys):
    attempts = iter([RuntimeError("nats down"), RuntimeError("nats down"), None])
    loops = []

    def fail(*args):
        loops.append(args)
        error = next(attempts)
        if error:
            raise error
        raise SystemExit

    def wait(delay):
        raise ConnectionError("redis down")

    monkeypatch.setattr(lanes, "_loop", fail)
    sleeps = []
    with pytest.raises(SystemExit):
        lanes._serve({}, wait, sleeps.append)

    assert sleeps == [lanes.RETRY_S, lanes.RETRY_S]
    assert len(loops) == 3
    assert "hive lane spokes retry wait failed (ConnectionError: redis down)" in capsys.readouterr().err


def test_a_failed_lane_loop_is_logged_and_started_again(monkeypatch, capsys):
    attempts = iter([RuntimeError("nats down"), None])

    loops = []

    def fail(*args):
        loops.append(args)
        error = next(attempts)
        if error:
            raise error
        raise SystemExit

    monkeypatch.setattr(lanes, "_loop", fail)
    waits = []
    with pytest.raises(SystemExit):
        lanes._serve({"HIVE_EXCLUDED": "master"}, waits.append)

    assert waits == [lanes.RETRY_S]
    assert loops == [({"HIVE_EXCLUDED": "master"},)] * 2
    assert "lane spokes stopped (RuntimeError: nats down); starting again" in capsys.readouterr().err


def test_the_lane_loop_binds_the_bus_from_its_environment_and_runs_as_this_hive(monkeypatch):
    from scripts.events import factory
    from scripts.swarm import commands, store
    from scripts.swarm import runtime as herdr

    bus = Mock()
    configs, served = [], []
    monkeypatch.setattr(factory, "open_bus", lambda config: configs.append(config) or bus)
    monkeypatch.setattr(store, "connect", lambda: "swarm store")
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    monkeypatch.setattr(herdr, "worker_runtime", lambda: "herdr")
    monkeypatch.setattr(lanes, "run", lambda *args: served.append(args))
    environ = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://bus:4222", "HIVE_EXCLUDED": "master,ci"}

    lanes._loop(environ)

    assert [(c.backend, c.url, c.provision) for c in configs] == [("nats", "nats://bus:4222", False)]
    [(seen_store, seen_bus, runtime, hive, taken)] = served
    assert (seen_store, seen_bus, hive, taken) == ("swarm store", bus, "hive-a", ("eng", "review", "plan"))
    assert (type(runtime).__name__, runtime.herdr) == ("LocalHerdrRuntime", "herdr")
    bus.close.assert_called_once_with()


@pytest.mark.feature("hub-hive-one-claude-cap")
def test_the_lane_spokes_spawn_on_the_worker_claude_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import factory
    from scripts.swarm import capacity, commands, store

    served: list[tuple[Any, ...]] = []
    monkeypatch.setattr(factory, "open_bus", lambda config: Mock())
    monkeypatch.setattr(store, "connect", lambda: "swarm store")
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    monkeypatch.setattr(lanes, "run", lambda *args: served.append(args))

    lanes._loop({})

    [(_, _, runtime, _, _)] = served
    assert runtime.herdr.quota_accounts is capacity.worker_accounts


@pytest.mark.feature("hub-holds-task-after-spawn-refusal")
def test_a_refused_give_back_carries_its_refusal_to_the_hub(hub: SimpleNamespace) -> None:
    lanes.LaneTasks(hub.bus, "hive-a", Mock()).reopen(offer(), "no claude account has placeable quota seats")

    assert hub.hub.seen == [
        (
            "reopen",
            "rig",
            {
                "op": "reopen",
                "hive": "hive-a",
                "task": "t1",
                "lane": "eng",
                "generation": 2,
                "refused": "no claude account has placeable quota seats",
            },
        )
    ]


def test_the_lane_loop_reads_no_excluded_lanes_as_every_lane(monkeypatch):
    from scripts.events import factory
    from scripts.swarm import commands, store
    from scripts.swarm import runtime as herdr

    served = []
    monkeypatch.setattr(factory, "open_bus", lambda config: Mock())
    monkeypatch.setattr(store, "connect", lambda: "swarm store")
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    monkeypatch.setattr(herdr, "worker_runtime", lambda: "herdr")
    monkeypatch.setattr(lanes, "run", lambda *args: served.append(args))

    lanes._loop({})

    assert served[0][4] == lanes.LANES


@pytest.mark.feature("root-hive-lane-spokes")
def test_hive_run_loads_the_operator_env_then_starts_the_lane_spokes_before_the_telemetry_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    from scripts.hive import cli, daemon

    order = []
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: order.append(("env",)))
    monkeypatch.setattr(lanes, "serve", lambda environ: order.append(("lanes", environ is os.environ)))
    monkeypatch.setattr(daemon, "run", lambda connect: order.append(("telemetry",)))

    assert cli._daemon("run") == 0
    assert order == [("env",), ("lanes", True), ("telemetry",)]


@pytest.mark.feature("hive-service-start-ensures-serena-router")
def test_hive_run_ensures_the_serena_router_before_the_lane_spokes_and_starts_even_when_it_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import serena_router_daemon
    from scripts.hive import cli, daemon

    order: list[tuple[str, ...]] = []

    def ensure() -> bool:
        order.append(("router",))
        return False

    monkeypatch.setattr(daemon, "fill_operator_env", lambda: order.append(("env",)))
    monkeypatch.setattr(serena_router_daemon, "ensure", ensure)
    monkeypatch.setattr(lanes, "serve", lambda environ: order.append(("lanes",)))
    monkeypatch.setattr(daemon, "run", lambda connect: order.append(("telemetry",)))

    assert cli._daemon("run") == 0
    assert order == [("env",), ("router",), ("lanes",), ("telemetry",)]


class Host:
    """One hive's CPU as its lane spokes read it: each launch's startup CPU shows in every reading after its spawn,
    because a spawn blocks the lane loop for longer than a heartbeat."""

    def __init__(self, used: float, startup: float) -> None:
        self.used, self.startup = used, startup
        self.launched: list[str] = []

    def reading(self) -> dict[str, Any]:
        return {"cpus": 16, "load5": 12.0, "used_cpus": self.used + self.startup * len(self.launched)}

    def spawn(self, request: Any) -> Outcome:
        self.launched.append(request.task["id"])
        placed = SimpleNamespace(
            pane_id=f"pane-{len(self.launched)}", harness="claude", account="slot-a", launched_at=1
        )
        return Outcome("spawn", Status.OK, "local", placed)


def admitting(slug: str, request: dict[str, Any]) -> dict[str, Any]:
    task = request["task"]
    return {
        "hive": request["hive"],
        "name": f"{request['lane']}@rig-{task}",
        "task": {
            "id": task,
            "seat": f"{request['lane']}-1@rig",
            "execution_id": f"x-{task}",
            "execution_generation": 1,
            "claim_generation": 2,
        },
    }


def late_hub(reopened: list[tuple[str, str]]) -> type[lanes.LaneTasks]:
    """Lane tasks whose hub answers each first admit ask after the spoke's wait and the ask again at once, recording
    each reopen with its refusal."""
    from scripts.hive import admission
    from scripts.swarm_v2.runtime.base import SpawnRequest

    asked: set[str] = set()

    class LateHub(lanes.LaneTasks):
        def request(self, event: Envelope) -> SpawnRequest | None:
            if event.key not in asked:
                asked.add(event.key)
                raise admission.Unanswered("no responders for 'slots.rig.hive-a'")
            admitted = admitting(event.swarm, {"hive": self.hive, "task": event.key, "lane": event.data["lane"]})
            return SpawnRequest(self.configs(event.swarm), event.data["lane"], admitted["name"], admitted["task"])

        def reopen(self, event: Envelope, refused: str = "") -> None:
            reopened.append((event.key, refused))

        def launched(self, event: Envelope, placed: Any) -> None:
            return None

    return LateHub


def late_passes(
    monkeypatch: pytest.MonkeyPatch, host: Host, passes: int
) -> tuple[list[list[str]], list[tuple[str, str]]]:
    """Runs lane passes of eng, ci and review on one hive whose hub answers each first admit ask late, returning each
    pass's outcomes and the reopens the hive asked for."""
    reopened: list[tuple[str, str]] = []
    monkeypatch.setattr(lanes, "LaneTasks", late_hub(reopened))
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: host.reading())
    bus = open_bus(BusConfig(scoped=True))
    for task, lane in (("t1", "eng"), ("t2", "ci"), ("t3", "review")):
        bus.queue(f"swarm.rig.ready.{lane}", QueuePolicy()).offer(offer(task, lane))
    runtime = Mock()
    runtime.spawn.side_effect = host.spawn
    store, taken, held = configs({"rig": "events"}), ("eng", "ci", "review"), {}
    try:
        outcomes = [lanes.run_once(store, bus, runtime, "hive-a", taken, 0, held) for _ in range(passes)]
    finally:
        bus.close()
    return outcomes, reopened


@pytest.mark.feature("hive-spoke-committed-launches")
def test_three_lanes_polling_in_one_beat_with_room_for_one_admit_exactly_one(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(used=12.3, startup=1.5)
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 16, "load5": 12.0, "used_cpus": host.used})
    hub.hub.admit = lambda slug, request: (hub.hub.seen.append(("admit", slug, request)), admitting(slug, request))[1]
    for task, lane in (("t1", "eng"), ("t2", "ci"), ("t3", "review")):
        hub.bus.queue(f"swarm.rig.ready.{lane}", QueuePolicy()).offer(offer(task, lane))
    runtime = Mock()
    runtime.spawn.side_effect = host.spawn

    outcomes = lanes.run_once(configs({"rig": "events"}), hub.bus, runtime, "hive-a", ("eng", "ci", "review"), 0, {})

    assert outcomes == ["started", "held", "held"]
    assert host.launched == ["t1"]
    assert [request["task"] for name, _, request in hub.hub.seen if name == "admit"] == ["t1"]


@pytest.mark.feature("hive-spoke-launch-time-room")
def test_a_burst_of_late_admissions_launches_only_while_the_host_reading_has_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import admission

    host = Host(used=11.0, startup=1.5)

    outcomes, reopened = late_passes(monkeypatch, host, 2)

    assert outcomes[0] == ["asked"] * 3
    assert host.launched == ["t1"]
    assert host.reading()["used_cpus"] <= admission.HOST_PERCENT * 16 / 100
    assert reopened == [("t2", ""), ("t3", "")]


@pytest.mark.feature("hive-spoke-committed-launches")
def test_offers_other_lanes_hold_never_refuse_the_first_late_admission_at_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = Host(used=11.5, startup=0.0)

    outcomes, reopened = late_passes(monkeypatch, host, 2)

    assert outcomes == [["asked", "asked", "held"], ["started", "started", "held"]]
    assert host.launched == ["t1", "t2"]
    assert reopened == []


@pytest.mark.feature("hive-spoke-committed-launches")
def test_two_swarms_polling_in_one_beat_with_room_for_one_admit_exactly_one(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(used=12.3, startup=1.5)
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: {"cpus": 16, "load5": 12.0, "used_cpus": host.used})
    hub.hub.admit = lambda slug, request: (hub.hub.seen.append(("admit", slug, request)), admitting(slug, request))[1]
    for slug in ("a", "b"):
        hub.bus.queue(f"swarm.{slug}.ready.eng", QueuePolicy()).offer(replace(offer(f"t-{slug}"), swarm=slug))
    runtime = Mock()
    runtime.spawn.side_effect = host.spawn

    outcomes = lanes.run_once(configs({"a": "events", "b": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {})

    assert outcomes == ["started", "held"]
    assert host.launched == ["t-a"]
    assert [slug for name, slug, _ in hub.hub.seen if name == "admit"] == ["a"]


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_swarm_whose_pending_store_fails_never_stops_another_swarms_take(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = Host(used=4.0, startup=1.5)
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: host.reading())
    holding = spoke.Spoke.holding

    def broken(self: spoke.Spoke) -> bool:
        if self.config.swarm.slug == "b":
            raise RuntimeError("scoped state migration is incomplete")
        return holding(self)

    monkeypatch.setattr(spoke.Spoke, "holding", broken)
    hub.hub.admit = lambda slug, request: (hub.hub.seen.append(("admit", slug, request)), admitting(slug, request))[1]
    hub.bus.queue("swarm.a.ready.eng", QueuePolicy()).offer(replace(offer("t-a"), swarm="a"))
    runtime = Mock()
    runtime.spawn.side_effect = host.spawn

    outcomes = lanes.run_once(configs({"a": "events", "b": "events"}), hub.bus, runtime, "hive-a", ("eng",), 0, {})

    assert outcomes[0] == "started"
    assert host.launched == ["t-a"]


@pytest.mark.feature("hive-spoke-committed-launches")
def test_an_offer_held_by_a_swarm_the_hive_no_longer_serves_never_cuts_another_take(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = Host(used=12.3, startup=0.0)
    monkeypatch.setattr(lanes, "LaneTasks", late_hub([]))
    monkeypatch.setattr(spoke.Spoke, "_measure", lambda self: host.reading())
    bus = open_bus(BusConfig(scoped=True))
    bus.queue("swarm.b.ready.eng", QueuePolicy()).offer(replace(offer("t-b"), swarm="b"))
    runtime, held = Mock(), {}
    try:
        first = lanes.run_once(configs({"a": "events", "b": "events"}), bus, runtime, "hive-a", ("eng",), 0, held)
        bus.queue("swarm.a.ready.eng", QueuePolicy()).offer(replace(offer("t-a"), swarm="a"))
        second = lanes.run_once(configs({"a": "events"}), bus, runtime, "hive-a", ("eng",), 0, held)
    finally:
        bus.close()

    assert first == ["empty", "asked"]
    assert second == ["asked"]
