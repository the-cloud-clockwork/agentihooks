from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest


def reading(**changes):
    return {"cpus": 32, "load5": 0, "available_mb": 60000, "total_mb": 64000, **changes}


@pytest.fixture(autouse=True)
def live_readiness(monkeypatch):
    from scripts.swarm import readiness
    from tests.swarm.test_readiness import doc, snapshot, task

    document = doc([task(key) for key in ("task-a", "task-b", "new-0", "new-1", "new-2")])
    monkeypatch.setattr(readiness.Source, "snapshot", lambda _, slug: snapshot(document))
    return document


def test_default_readiness_loads_the_spokes_own_swarm(rig, live_readiness, monkeypatch):
    from scripts.swarm import readiness
    from tests.swarm.test_readiness import snapshot

    load = Mock(return_value=snapshot(live_readiness))
    monkeypatch.setattr(readiness.Source, "snapshot", load)
    assert rig.spoke.poll(1) == "started"
    load.assert_called_once_with("rig")


@pytest.mark.parametrize(
    "measured",
    [None, reading(pod_cpus=1, pod_load=1), reading(pod_available_mb=0, pod_total_mb=4096)],
)
def test_a_spoke_does_not_take_work_until_its_local_cgroup_admits_another_agent(measured):
    from scripts.hive.spoke import Spoke, SpokeConfig

    bus, runtime, tasks = Mock(), Mock(), Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    spoke = Spoke(SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a"), bus, runtime, tasks, lambda: measured)

    assert spoke.poll(17) == "held"
    bus.queue.assert_not_called()
    runtime.spawn.assert_not_called()
    tasks.request.assert_not_called()


def test_an_admitted_spoke_takes_only_from_its_own_lane_with_the_requested_timeout():
    from scripts.events.config import QueuePolicy
    from scripts.hive.spoke import Spoke, SpokeConfig

    bus, runtime, tasks = Mock(), Mock(), Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.return_value.take.return_value = None
    policy = QueuePolicy(max_deliver=3, backoff_ms=(10, 20))
    spoke = Spoke(SpokeConfig(SimpleNamespace(slug="rig"), "ci", "hive-a", policy), bus, runtime, tasks, reading)

    assert spoke.poll(23) == "empty"
    bus.queue.assert_called_once_with("swarm.rig.ready.ci", policy)
    bus.queue.return_value.take.assert_called_once_with(23)
    runtime.spawn.assert_not_called()


@pytest.fixture
def rig():
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.events.envelope import Envelope
    from scripts.events.memory import open_bus
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    policy = QueuePolicy(max_deliver=3, backoff_ms=(10, 20))
    clock = SimpleNamespace(now=0)
    bus = open_bus(BusConfig(), clock=lambda: clock.now)
    config = SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a", policy)
    tasks, runtime = Mock(), Mock()
    request = SpawnRequest(
        config.swarm,
        "eng",
        "agent-a",
        {"id": "task-a", "execution_id": "execution-a", "execution_generation": 7, "claim_generation": 3},
    )
    tasks.request.return_value = request
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        SimpleNamespace(pane_id="pane-a", harness="claude", account="slot-a", launched_at=1_500),
    )
    event = Envelope(
        "ready-a",
        "task.ready",
        "rig",
        "task",
        "task-a",
        0,
        12,
        "readiness",
        {"lane": "eng", "generation": 0, "quota": {}},
    )
    queue = bus.queue("swarm.rig.ready.eng", policy)
    queue.offer(event)
    spoke = Spoke(config, bus, runtime, tasks, reading)
    yield SimpleNamespace(
        bus=bus,
        queue=queue,
        config=config,
        tasks=tasks,
        runtime=runtime,
        event=event,
        spoke=spoke,
        request=request,
        clock=clock,
    )
    bus.close()


def test_only_one_spoke_can_claim_duplicate_offers_of_the_same_task_generation(rig):
    from dataclasses import replace

    from scripts.hive.spoke import Spoke

    rig.queue.offer(replace(rig.event, id="duplicate-a"))
    other_tasks = Mock()
    other = Spoke(replace(rig.config, hive="hive-b"), rig.bus, Mock(), other_tasks, reading)
    raced = []

    def request(event):
        raced.append(other.poll())
        return rig.request

    rig.tasks.request.side_effect = request
    assert rig.spoke.poll() == "started"
    assert raced == ["busy"]
    rig.tasks.request.assert_called_once_with(rig.event)
    other_tasks.request.assert_not_called()
    rig.runtime.spawn.assert_called_once_with(
        replace(rig.request, task={**rig.request.task, "claim_fence": ANY, "account_slot_hive": "hive-a"})
    )


def test_a_withdrawn_task_is_terminated_without_launching(rig):
    rig.tasks.request.return_value = None
    assert rig.spoke.poll() == "withdrawn"
    assert rig.queue.take(0) is None
    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-restart-waits-lane-launches")
@pytest.mark.parametrize("raises", [False, True])
def test_a_launch_of_a_taken_offer_holds_the_restart_until_it_ends(rig: SimpleNamespace, raises: bool) -> None:
    from scripts.hive import dispatch

    placed, held = rig.runtime.spawn.return_value, list[bool]()

    def spawn(request: object) -> object:
        held.append(dispatch.busy())
        if raises:
            raise RuntimeError("response lost")
        return placed

    rig.runtime.spawn.side_effect = spawn
    assert dispatch.busy() is False
    assert rig.spoke.poll() == ("retry" if raises else "started")
    assert held == [True]
    assert dispatch.busy() is False


@pytest.mark.feature("hive-restart-waits-lane-launches")
def test_a_launch_asked_again_holds_the_restart_and_a_waiting_ask_does_not(rig: SimpleNamespace) -> None:
    from scripts.hive import admission, dispatch

    placed, held = rig.runtime.spawn.return_value, list[bool]()

    def spawn(request: object) -> object:
        held.append(dispatch.busy())
        return placed

    rig.runtime.spawn.side_effect = spawn
    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), rig.request]
    assert rig.spoke.poll() == "asked"
    assert dispatch.busy() is False
    assert rig.spoke.poll() == "started"
    assert held == [True]
    assert dispatch.busy() is False


@pytest.mark.feature("hive-restart-waits-lane-launches")
def test_a_spoke_that_finds_no_offer_never_holds_the_restart(rig: SimpleNamespace) -> None:
    from scripts.hive import dispatch

    assert rig.spoke.poll() == "started"
    held: list[bool] = []

    def measure() -> dict[str, object]:
        held.append(dispatch.busy())
        return reading()

    rig.spoke.measure = measure
    assert rig.spoke.poll() == "empty"
    assert held == [False]
    assert dispatch.busy() is False


@pytest.mark.feature("hub-admission-hive-max-agents")
def test_an_offer_held_at_max_agents_stays_queued_and_a_hive_below_its_cap_takes_it(rig: SimpleNamespace) -> None:
    import json

    from scripts.hive import admission
    from scripts.hive.spoke import Spoke, claim_key

    rig.tasks.request.side_effect = admission.Held("2 of 2 agents on the hive")
    assert rig.spoke.poll() == "held"
    rig.runtime.spawn.assert_not_called()
    rig.tasks.reopen.assert_not_called()
    assert json.loads(rig.bus.state("spoke-work").get(claim_key(rig.event)).value) == {"state": "ready"}

    rig.clock.now += rig.config.policy.ack_wait_ms
    other_tasks, other_runtime = Mock(), Mock()
    other_tasks.request.return_value = rig.request
    other_runtime.spawn.return_value = rig.runtime.spawn.return_value
    other = Spoke(replace(rig.config, hive="hive-b"), rig.bus, other_runtime, other_tasks, reading)

    assert other.poll() == "started"
    other_tasks.request.assert_called_once_with(rig.event)
    other_runtime.spawn.assert_called_once()


@pytest.mark.feature("events-started-working")
def test_a_spoke_spawns_through_the_runtime_then_publishes_started_before_acknowledging(rig):
    from scripts.events.envelope import Envelope

    observed = []
    real_take = rig.queue.take
    real_publish = rig.bus.events.publish

    def take(timeout_ms):
        delivery = real_take(timeout_ms)
        real_ack = delivery.ack

        def ack():
            observed.append("ack")
            real_ack()

        delivery.ack = ack
        return delivery

    def publish(subject, event):
        observed.append((subject, event))
        return real_publish(subject, event)

    rig.queue.take = take
    rig.bus.events.publish = publish
    rig.runtime.spawn.side_effect = lambda request: (observed.append("spawn"), rig.runtime.spawn.return_value)[1]

    assert rig.spoke.poll() == "started"
    rig.runtime.spawn.assert_called_once_with(
        replace(rig.request, task={**rig.request.task, "claim_fence": ANY, "account_slot_hive": "hive-a"})
    )
    assert observed[0] == "spawn"
    subject, event = observed[1]
    assert subject == "swarm.rig.execution.started"
    assert isinstance(event, Envelope)
    assert (event.type, event.swarm, event.entity, event.key, event.version, event.author, event.cause) == (
        "execution.started",
        "rig",
        "execution",
        "execution-a",
        7,
        "hive-a",
        "ready-a",
    )
    request = rig.runtime.spawn.call_args.args[0]
    assert event.data == {
        "task": "task-a",
        "task_generation": 3,
        "claim_key": request.task["claim_fence"]["key"],
        "claim_revision": request.task["claim_fence"]["revision"],
        "generation": 7,
        "lane": "eng",
        "hive": "hive-a",
        "name": "agent-a",
        "pane_id": "pane-a",
        "launched_at": 1_500,
        "harness": "claude",
        "account": "slot-a",
        "conversation_id": "",
        "overlays": [],
    }
    assert observed[2:] == ["ack"]
    assert real_take(0) is None


@pytest.mark.feature("hub-conversation-overlays")
def test_the_started_event_carries_the_placed_conversation_and_overlays(rig: SimpleNamespace) -> None:
    from scripts.swarm.tick import Placed
    from scripts.swarm_v2.runtime.base import Outcome, Status

    placed = Placed("pane-a", "codex", "slot-a", conversation_id="thread-a", overlays=["tuner", "brain"])
    rig.runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    published = []
    real_publish = rig.bus.events.publish
    rig.bus.events.publish = lambda subject, event: (published.append(event), real_publish(subject, event))[1]

    assert rig.spoke.poll() == "started"

    [event] = published
    assert (event.data["conversation_id"], event.data["overlays"]) == ("thread-a", ["tuner", "brain"])


@pytest.mark.feature("events-started-working")
def test_a_spawn_without_a_launch_time_starts_at_the_spoke_clock(rig):
    from scripts.hive.spoke import Spoke
    from scripts.swarm_v2.runtime.base import Outcome, Status

    published = []
    real_publish = rig.bus.events.publish

    def publish(subject, event):
        published.append(event)
        return real_publish(subject, event)

    rig.bus.events.publish = publish
    rig.runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        SimpleNamespace(pane_id="pane-a", harness="claude", account="slot-a", launched_at=0),
    )
    spoke = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, reading, clock=lambda: 4_242)

    assert spoke.poll() == "started"
    assert [event.data["launched_at"] for event in published] == [4_242]


@pytest.mark.feature("events-launch-decision-record")
def test_a_failing_launch_report_never_holds_back_the_started_event(rig, capsys):
    observed = []
    real_publish = rig.bus.events.publish

    def publish(subject, event):
        observed.append(subject)
        return real_publish(subject, event)

    def launched(event, placed):
        observed.append("launched")
        raise TimeoutError("hub timeout")

    real_take = rig.queue.take

    def take(timeout_ms):
        delivery = real_take(timeout_ms)
        real_ack = delivery.ack

        def ack():
            observed.append("ack")
            real_ack()

        delivery.ack = ack
        return delivery

    rig.queue.take = take
    rig.bus.events.publish = publish
    rig.tasks.launched.side_effect = launched

    assert rig.spoke.poll() == "started"
    assert observed == ["swarm.rig.execution.started", "ack", "launched"]
    [(event, placed)] = [call.args for call in rig.tasks.launched.call_args_list]
    assert event == rig.event
    assert vars(placed) == {"harness": "claude", "profile": "", "account": "slot-a", "model": "", "effort": ""}
    assert real_take(0) is None
    assert (
        "hive spoke for swarm rig lane eng launch report failed (TimeoutError: hub timeout)" in capsys.readouterr().err
    )


@pytest.mark.feature("events-launch-decision-record")
def test_a_redelivered_started_offer_reports_its_stored_launch_decision_again(rig):
    from dataclasses import replace

    rig.runtime.spawn.return_value.value.profile = "engineer"
    rig.tasks.launched.side_effect = [TimeoutError("hub timeout"), None]
    assert rig.spoke.poll() == "started"

    rig.queue.offer(replace(rig.event, id="ready-again"))
    assert rig.spoke.poll() == "started"

    rig.runtime.spawn.assert_called_once()
    assert [(call.args[0].id, vars(call.args[1])) for call in rig.tasks.launched.call_args_list] == [
        (offer, {"harness": "claude", "profile": "engineer", "account": "slot-a", "model": "", "effort": ""})
        for offer in ("ready-a", "ready-again")
    ]


@pytest.mark.feature("events-launch-decision-record")
def test_a_started_claim_stored_without_a_launch_decision_reports_nothing(rig):
    import json

    from scripts.hive.spoke import claim_key

    assert rig.spoke.poll() == "started"
    claims = rig.bus.state("spoke-work")
    entry = claims.get(claim_key(rig.event))
    stored = json.loads(entry.value)
    del stored["launch"]
    claims.update(claim_key(rig.event), json.dumps(stored).encode(), entry.revision)
    rig.tasks.launched.reset_mock()

    rig.queue.offer(replace(rig.event, id="ready-again"))
    assert rig.spoke.poll() == "started"
    rig.tasks.launched.assert_not_called()


@pytest.mark.feature("events-launch-decision-record")
def test_a_recovered_started_claim_reports_its_launch_decision_before_taking_work(rig, monkeypatch):
    from scripts.hive import spoke

    real_publish = rig.bus.events.publish
    rig.bus.events.publish = Mock(side_effect=RuntimeError("bus unavailable"))
    assert rig.spoke.poll() == "retry"
    rig.tasks.launched.assert_not_called()
    rig.bus.events.publish = real_publish
    full = spoke.admission.Room(0, spoke.admission.CPU, "busy")
    monkeypatch.setattr(spoke.admission, "room", lambda value, **_: full)

    assert rig.spoke.poll() == "started"

    assert [(call.args[0], vars(call.args[1])) for call in rig.tasks.launched.call_args_list] == [
        (rig.event, {"harness": "claude", "profile": "", "account": "slot-a", "model": "", "effort": ""})
    ]
    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("events-failed-launch-releases-admission")
@pytest.mark.parametrize(
    ("failure", "refused"), [("request", ()), ("outcome", ("no room",))], ids=["request", "outcome"]
)
def test_failed_work_is_nacked_with_backoff_and_can_be_claimed_on_retry(
    rig: SimpleNamespace, failure: str, refused: tuple[str, ...]
) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    if failure == "request":
        rig.tasks.request.side_effect = [RuntimeError("unavailable"), rig.request]
    else:
        rig.runtime.spawn.side_effect = [
            Outcome("spawn", Status.UNAVAILABLE, "local", detail="no room"),
            rig.runtime.spawn.return_value,
        ]
    assert rig.spoke.poll() == "retry"
    assert rig.queue.take(0) is None
    rig.tasks.reopen.assert_called_once_with(rig.event, *refused)
    rig.clock.now = 9
    assert rig.spoke.poll() == "empty"
    rig.clock.now = 10
    assert rig.spoke.poll() == "started"
    assert rig.runtime.spawn.call_count == (1 if failure == "request" else 2)


@pytest.mark.feature("hub-admission-late-answer-keeps-claim")
def test_an_admit_ask_that_times_out_asks_again_without_reopening_the_offer(rig: SimpleNamespace) -> None:
    from scripts.hive import admission

    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.one'"), rig.request]

    assert rig.spoke.poll() == "asked"

    rig.tasks.reopen.assert_not_called()
    assert rig.spoke.poll() == "started"
    assert rig.tasks.request.call_count == 2


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_a_late_kept_admission_launches_on_the_next_poll_after_the_hub_withdrew_its_offer(
    rig: SimpleNamespace,
) -> None:
    import json

    from scripts.hive import admission

    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), rig.request]

    assert rig.spoke.poll() == "asked"
    assert claim(rig) == {"state": "asked", "owner": "hive-a"}
    pending = rig.bus.state("spoke-pending")
    assert json.loads(pending.get(rig.spoke._pending_key).value)["event"] == rig.event.to_dict()
    assert rig.queue.withdraw(lambda event: True) == 1

    assert rig.spoke.poll() == "started"

    assert rig.tasks.request.call_args_list == [((rig.event,),)] * 2
    rig.tasks.reopen.assert_not_called()
    rig.runtime.spawn.assert_called_once()
    assert claim(rig)["state"] == "started"
    assert pending.get(rig.spoke._pending_key).value == b"{}"


@pytest.mark.feature("hub-admission-hive-asks-again")
@pytest.mark.parametrize(
    ("answer", "outcome", "state", "kept"),
    [
        ("unanswered", "asked", {"state": "asked", "owner": "hive-a"}, True),
        ("held", "held", {"state": "ready"}, False),
        ("refused", "withdrawn", {"state": "withdrawn"}, False),
    ],
)
def test_an_admission_asked_again_keeps_asking_returns_a_held_offer_and_drops_a_refused_one(
    rig: SimpleNamespace, answer: str, outcome: str, state: dict[str, str], kept: bool
) -> None:
    import json

    from scripts.hive import admission

    again = {
        "unanswered": admission.Unanswered("no responders for 'slots.rig.hive-a'"),
        "held": admission.Held("2 of 2 agents on the hive"),
        "refused": None,
    }[answer]
    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), again]
    assert rig.spoke.poll() == "asked"

    assert rig.spoke.poll() == outcome

    assert claim(rig) == state
    assert (json.loads(rig.bus.state("spoke-pending").get(rig.spoke._pending_key).value) != {}) is kept
    assert rig.tasks.request.call_count == 2
    rig.tasks.reopen.assert_not_called()
    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("hub-admission-hive-asks-again")
@pytest.mark.parametrize("failure", ["unavailable", "ambiguous"])
def test_an_admission_asked_again_whose_launch_fails_settles_like_a_first_launch(
    rig: SimpleNamespace, failure: str
) -> None:
    import json

    from scripts.hive import admission
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), rig.request]
    if failure == "unavailable":
        rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="no room")
    else:
        rig.runtime.spawn.side_effect = RuntimeError("response lost")
    assert rig.spoke.poll() == "asked"

    assert rig.spoke.poll() == "retry"

    pending = json.loads(rig.bus.state("spoke-pending").get(rig.spoke._pending_key).value)
    if failure == "unavailable":
        assert claim(rig) == {"state": "ready"}
        assert pending == {}
        rig.tasks.reopen.assert_called_once_with(rig.event, "no room")
    else:
        assert claim(rig) == {"state": "launching", "owner": "hive-a", "name": "agent-a"}
        assert pending["event"] == rig.event.to_dict()
        rig.tasks.reopen.assert_not_called()


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_a_spoke_asking_again_logs_each_unanswered_ask_and_takes_no_new_offer(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission

    unanswered = admission.Unanswered("no responders for 'slots.rig.hive-a'")
    rig.tasks.request.side_effect = [unanswered, unanswered]
    assert rig.spoke.poll() == "asked"
    assert rig.queue.take(0) is None
    rig.queue.offer(replace(rig.event, id="ready-b", key="task-b"))

    assert rig.spoke.poll() == "asked"

    assert rig.tasks.request.call_args_list == [((rig.event,),)] * 2
    line = "hive spoke for swarm rig lane eng poll failed (Unanswered: no responders for 'slots.rig.hive-a')"
    assert capsys.readouterr().err.count(line) == 2
    assert rig.queue.take(0).event.key == "task-b"


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_a_pending_admission_another_hive_now_asks_for_is_dropped(rig: SimpleNamespace) -> None:
    pending = seed_pending(rig, {"state": "asked", "owner": "hive-b"})
    rig.spoke.measure = lambda: None

    assert rig.spoke.poll() == "held"

    assert pending.get(rig.spoke._pending_key).value == b"{}"
    assert claim(rig) == {"state": "asked", "owner": "hive-b"}
    rig.tasks.request.assert_not_called()
    rig.spoke.measure = reading
    assert rig.queue.withdraw(lambda event: event.key == "task-a") == 1
    other = replace(rig.event, id="ready-b", key="task-b")
    rig.queue.offer(other)

    assert rig.spoke.poll() == "started"

    rig.tasks.request.assert_called_once_with(other)


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_an_admission_the_hub_leaves_unanswered_keeps_asking_past_the_delivery_cap(rig: SimpleNamespace) -> None:
    from scripts.hive import admission

    rig.tasks.request.side_effect = admission.Unanswered("no responders for 'slots.rig.hive-a'")
    polls = rig.config.policy.max_deliver + 2

    assert [rig.spoke.poll() for _ in range(polls)] == ["asked"] * polls

    assert rig.tasks.request.call_count == polls
    rig.tasks.reopen.assert_not_called()
    assert claim(rig) == {"state": "asked", "owner": "hive-a"}
    assert rig.bus.dead.consumer("audit", "dead.>").fetch(1, 0) == []


@pytest.mark.feature("hub-admission-hive-asks-again")
def test_an_admission_asked_again_gives_its_claim_back_when_the_launch_reading_has_no_room(
    rig: SimpleNamespace,
) -> None:
    import json

    from scripts.hive import admission

    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), rig.request]
    assert rig.spoke.poll() == "asked"
    rig.spoke.measure = lambda: None

    assert rig.spoke.poll() == "retry"

    rig.runtime.spawn.assert_not_called()
    assert claim(rig) == {"state": "ready"}
    assert json.loads(rig.bus.state("spoke-pending").get(rig.spoke._pending_key).value) == {}
    rig.tasks.reopen.assert_called_once_with(rig.event)


@pytest.mark.feature("hive-spoke-launch-time-room")
def test_an_admission_answered_in_time_gives_its_claim_back_when_the_launch_reading_has_no_room(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from scripts.hive import admission

    full = reading(cpus=16, load5=12.0, used_cpus=12.5)
    readings = iter([reading(), full])
    rig.spoke.measure = lambda: next(readings)

    assert rig.spoke.poll() == "retry"

    rig.runtime.spawn.assert_not_called()
    assert claim(rig) == {"state": "ready"}
    assert json.loads(rig.bus.state("spoke-pending").get(rig.spoke._pending_key).value) == {}
    rig.tasks.reopen.assert_called_once_with(rig.event)
    assert f"poll failed (SpawnUnavailable: spawn refused: {admission.refusal(admission.room(full))})" in (
        capsys.readouterr().err
    )


@pytest.mark.feature("hive-spoke-committed-launches")
def test_an_offer_another_spoke_holds_never_refuses_this_spokes_launch(rig: SimpleNamespace) -> None:
    from typing import Any, cast

    from scripts.hive.spoke import Committed

    count = Committed()
    count.spokes = cast(Any, [rig.spoke, SimpleNamespace(checked=0, holding=lambda: True)])
    rig.spoke.committed = count
    readings = iter([reading(cpus=16, load5=12.0, used_cpus=11.5), reading(cpus=16, load5=12.0, used_cpus=12.3)])
    rig.spoke.measure = lambda: next(readings)

    assert rig.spoke.poll() == "started"

    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_spoke_that_never_read_counts_every_launch_its_hive_recorded() -> None:
    from typing import Any, cast

    from scripts.hive.spoke import Committed, Spoke, SpokeConfig

    count = Committed()
    bus = Mock()
    bus.for_swarm.return_value = bus
    config = SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a", committed=count)
    worker = Spoke(config, bus, Mock(), Mock(), lambda: reading(cpus=16, load5=12.0, used_cpus=12.3), clock=lambda: 0)
    count.spokes = cast(Any, [worker])
    count.launched(0)

    assert worker._room(take=False).room == 0


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_hive_count_keeps_the_launches_some_spoke_has_not_read_since_or_the_trailing_minute_holds() -> None:
    from typing import Any, cast

    from scripts.hive.spoke import Committed

    alone = Committed()
    for at in (1, 2, 60_002):
        alone.launched(at)
    shared = Committed()
    shared.spokes = cast(Any, [SimpleNamespace(checked=10), SimpleNamespace(checked=20)])
    for at in (5, 10, 12, 25, 60_011):
        shared.launched(at)

    assert alone.launches == [2, 60_002]
    assert shared.launches == [10, 12, 25, 60_011]
    assert (shared.since(10), shared.since(12), shared.since(20)) == (4, 3, 2)


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_spoke_counts_offers_only_other_spokes_hold_and_only_before_a_take() -> None:
    from typing import Any, cast

    from scripts.hive.spoke import Committed

    count = Committed()
    first = SimpleNamespace(checked=0, holding=lambda: True)
    second = SimpleNamespace(checked=0, holding=lambda: True)
    count.spokes = cast(Any, [first, second])
    count.launched(5)

    assert count.pending(cast(Any, first), take=True) == 2
    assert count.pending(cast(Any, first), take=False) == 1


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_sibling_whose_pending_read_fails_counts_as_one_held_offer_and_never_fails_the_take(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from typing import Any, cast

    from scripts.hive.spoke import Committed

    def broken() -> bool:
        raise RuntimeError("scoped state migration is incomplete")

    count = Committed()
    polling = SimpleNamespace(checked=0, holding=lambda: False)
    count.spokes = cast(Any, [polling, SimpleNamespace(checked=0, holding=broken)])

    assert count.pending(cast(Any, polling), take=True) == 1
    assert count.pending(cast(Any, polling), take=False) == 0
    assert "pending read failed (RuntimeError: scoped state migration is incomplete)" in capsys.readouterr().err


@pytest.mark.feature("hive-spoke-committed-launches")
def test_a_spoke_holds_an_offer_only_while_its_pending_record_carries_one(rig: SimpleNamespace) -> None:
    import json

    assert rig.spoke.holding() is False
    pending = rig.bus.state("spoke-pending")
    revision = pending.create(rig.spoke._pending_key, json.dumps({"event": rig.event.to_dict(), "attempt": 1}).encode())
    assert rig.spoke.holding() is True
    pending.update(rig.spoke._pending_key, b"{}", revision)
    assert rig.spoke.holding() is False


def pod_reading(at: int, usec: int, load: float) -> dict[str, float]:
    return {
        "cpus": 32,
        "load5": 0,
        "available_mb": 60000,
        "total_mb": 64000,
        "pod_cpus": 7,
        "pod_load": load,
        "pod_cpu_usec": usec,
        "measured_at": at,
    }


def launch_line(shown: str, starting: int, found: object) -> str:
    return f"hive spoke for swarm rig lane eng launch reading {shown}, {starting} launches still starting, room {found}"


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_an_admission_answered_in_time_is_given_back_when_the_trailing_minute_pod_load_has_no_room(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission
    from scripts.hive.spoke import Committed

    rig.spoke.committed = Committed()
    readings = iter(
        [pod_reading(0, 0, 1.0), pod_reading(60_000, 300_000_000, 1.0), pod_reading(61_000, 317_200_000, 1.0)]
    )
    rig.spoke.measure = lambda: next(readings)
    rig.spoke._room(take=True)

    assert rig.spoke.poll() == "retry"

    rig.runtime.spawn.assert_not_called()
    assert claim(rig) == {"state": "ready"}
    rig.tasks.reopen.assert_called_once_with(rig.event)
    found = admission.room(pod_reading(61_000, 317_200_000, 5.2))
    shown = "pod load 5.20, trailing 5.20 over 61 s"
    expected = launch_line(shown, 0, f"0 ({found.reason}: {found.detail})")
    assert expected in capsys.readouterr().err.splitlines()


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_an_admission_asked_again_is_given_back_when_the_trailing_minute_pod_load_has_no_room(
    rig: SimpleNamespace,
) -> None:
    from scripts.hive import admission
    from scripts.hive.spoke import Committed

    rig.spoke.committed = Committed()
    rig.tasks.request.side_effect = [admission.Unanswered("no responders for 'slots.rig.hive-a'"), rig.request]
    readings = iter([pod_reading(0, 0, 1.0), pod_reading(61_000, 317_200_000, 1.0)])
    rig.spoke.measure = lambda: next(readings)
    assert rig.spoke.poll() == "asked"

    assert rig.spoke.poll() == "retry"

    rig.runtime.spawn.assert_not_called()
    assert claim(rig) == {"state": "ready"}
    rig.tasks.reopen.assert_called_once_with(rig.event)


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_a_launch_inside_the_trailing_minute_still_counts_as_starting_after_the_spoke_has_read_since(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission
    from scripts.hive.spoke import Committed

    count = Committed()
    count.spokes = [rig.spoke]
    rig.spoke.committed = count
    rig.spoke.clock = lambda: rig.clock.now
    readings = iter(
        [pod_reading(0, 0, 5.0), pod_reading(50_000, 250_000_000, 5.0), pod_reading(60_000, 300_000_000, 5.0)]
    )
    rig.spoke.measure = lambda: next(readings)
    rig.spoke._room(take=False)
    count.launched(40_000)
    rig.clock.now = 50_000
    assert rig.spoke._room(take=False).room == 0
    rig.clock.now = 60_000

    assert rig.spoke._room(take=False).room == 0

    found = admission.room(pod_reading(60_000, 300_000_000, 5.0), pending=1)
    expected = launch_line("pod load 5.00, trailing 5.00 over 60 s", 1, f"0 ({found.reason}: {found.detail})")
    assert capsys.readouterr().err.splitlines()[-1] == expected


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_a_launch_reading_shows_its_trailing_window_as_the_seconds_since_its_oldest_sample() -> None:
    from scripts.hive.spoke import _pod_shown

    measured = {**pod_reading(90_520, 300_000_000, 5.0), "trailing_pod_load": 4.5, "pod_load_since": 30_000}

    assert _pod_shown(measured) == "pod load 5.00, trailing 4.50 over 61 s"


@pytest.mark.feature("hive-spoke-trailing-minute-room")
@pytest.mark.parametrize(
    ("measured", "shown", "outcome"),
    [
        (None, "no pod load", "retry"),
        ({"cpus": 32, "load5": 0, "available_mb": 60000, "total_mb": 64000}, "no pod load", "started"),
        (
            {"cpus": 32, "load5": 0, "available_mb": 60000, "total_mb": 64000, "pod_cpus": 7, "pod_load": 1.0},
            "pod load 1.00",
            "started",
        ),
    ],
)
def test_every_launch_reading_logs_the_pod_load_it_judged_the_starting_launches_and_the_room(
    rig: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    measured: dict[str, float] | None,
    shown: str,
    outcome: str,
) -> None:
    from scripts.hive import admission
    from scripts.hive.spoke import Committed

    rig.spoke.committed = Committed()
    readings = iter([reading(), measured])
    rig.spoke.measure = lambda: next(readings)

    assert rig.spoke.poll() == outcome

    found = admission.room(measured)
    expected = launch_line(shown, 0, f"{found.room} ({found.reason}: {found.detail})")
    assert [line for line in capsys.readouterr().err.splitlines() if "launch reading" in line] == [expected]


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_a_spoke_without_its_hive_count_spawns_with_no_launch_reading_line(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rig.spoke.committed is None

    assert rig.spoke.poll() == "started"

    rig.runtime.spawn.assert_called_once()
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_the_trailing_minute_starts_at_the_newest_sample_a_minute_old_or_else_the_oldest() -> None:
    from scripts.hive.spoke import Committed

    count = Committed()
    assert count.trailing(pod_reading(0, 0, 9.0)) == pod_reading(0, 0, 9.0)

    young = count.trailing(pod_reading(30_000, 60_000_000, 0.5))
    edge = count.trailing(pod_reading(60_000, 150_000_000, 0.5))
    later = count.trailing(pod_reading(90_000, 240_000_000, 0.5))

    assert young == {**pod_reading(30_000, 60_000_000, 2.0), "trailing_pod_load": 2.0, "pod_load_since": 0}
    assert edge == {**pod_reading(60_000, 150_000_000, 2.5), "trailing_pod_load": 2.5, "pod_load_since": 0}
    assert later == {**pod_reading(90_000, 240_000_000, 3.0), "trailing_pod_load": 3.0, "pod_load_since": 30_000}
    assert count.samples == [(30_000, 60_000_000), (60_000, 150_000_000), (90_000, 240_000_000)]


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_a_trailing_reading_keeps_a_higher_own_pod_load_and_takes_the_trailing_one_when_it_has_none() -> None:
    from scripts.hive.spoke import Committed

    count = Committed()
    count.trailing(pod_reading(0, 0, 1.0))
    bare = {key: value for key, value in pod_reading(120_000, 120_000_000, 0).items() if key != "pod_load"}

    high = count.trailing(pod_reading(60_000, 60_000_000, 4.0))
    without = count.trailing(bare)

    assert high == {**pod_reading(60_000, 60_000_000, 4.0), "trailing_pod_load": 1.0, "pod_load_since": 0}
    assert without == {**bare, "pod_load": 1.0, "trailing_pod_load": 1.0, "pod_load_since": 60_000}


@pytest.mark.feature("hive-spoke-trailing-minute-room")
def test_a_reading_without_an_older_sample_or_a_pod_counter_keeps_its_own_pod_load() -> None:
    from scripts.hive.spoke import Committed

    count = Committed()
    plain = {"cpus": 32, "load5": 0, "pod_load": 1.0}
    assert count.trailing(None) is None
    assert count.trailing(plain) is plain
    assert count.samples == []
    count.trailing(pod_reading(50_000, 500_000_000, 1.0))

    assert count.trailing(pod_reading(40_000, 600_000_000, 1.5)) == pod_reading(40_000, 600_000_000, 1.5)
    assert count.samples == [(40_000, 600_000_000)]
    assert count.trailing(pod_reading(45_000, 1_000, 2.0)) == pod_reading(45_000, 1_000, 2.0)
    assert count.samples == [(45_000, 1_000)]
    assert count.trailing(pod_reading(45_000, 1_000, 2.5)) == pod_reading(45_000, 1_000, 2.5)
    assert count.samples == [(45_000, 1_000)]
    quiet = count.trailing(pod_reading(46_000, 1_000, 0.0))
    assert quiet == {**pod_reading(46_000, 1_000, 0.0), "trailing_pod_load": 0.0, "pod_load_since": 45_000}


def node_reading(at: int, ticks: list[int] | None, used: float) -> dict[str, object]:
    shown = {**pod_reading(at, 1_000 * at, 1.0), "cpus": 16, "load5": 12.0, "pod_cpus": 14, "used_cpus": used}
    return {**shown, "cpu_ticks": ticks} if ticks else shown


@pytest.mark.feature("hive-spoke-node-trailing-minute")
def test_a_burst_between_the_take_and_the_launch_leaves_an_offer_its_room_when_the_minute_has_it(
    rig: SimpleNamespace,
) -> None:
    from scripts.hive.spoke import Committed

    rig.spoke.committed = Committed()
    readings = iter(
        [
            node_reading(0, [500, 800], 10.0),
            node_reading(60_000, [60_500, 96_800], 8.0),
            node_reading(63_000, [65_000, 101_600], 15.0),
        ]
    )
    rig.spoke.measure = lambda: next(readings)
    rig.spoke._room(take=True)

    assert rig.spoke.poll() == "started"

    rig.runtime.spawn.assert_called_once()
    rig.tasks.reopen.assert_not_called()


@pytest.mark.feature("hive-spoke-node-trailing-minute")
def test_a_quiet_moment_takes_no_offer_when_the_node_was_full_over_the_minute(rig: SimpleNamespace) -> None:
    from scripts.hive.spoke import Committed

    rig.spoke.committed = Committed()
    readings = iter([node_reading(0, [500, 800], 14.0), node_reading(60_000, [84_500, 96_800], 2.0)])
    rig.spoke.measure = lambda: next(readings)
    rig.spoke._room(take=True)

    assert rig.spoke.poll() == "held"

    rig.tasks.request.assert_not_called()


@pytest.mark.feature("hive-spoke-node-trailing-minute")
def test_the_processors_used_cover_the_window_of_the_pod_load() -> None:
    from scripts.hive.spoke import Committed

    count = Committed()
    assert count.trailing(node_reading(0, [500, 800], 9.0)) == node_reading(0, [500, 800], 9.0)

    used = [
        (count.trailing(node_reading(at, ticks, 1.0)) or {})["used_cpus"]
        for at, ticks in ((30_000, [24_500, 48_800]), (60_000, [84_500, 96_800]), (90_000, [96_500, 144_800]))
    ]

    assert used == [8.0, 14.0, 12.0]
    assert sorted(count.ticks) == [30_000, 60_000, 90_000]


@pytest.mark.feature("hive-spoke-node-trailing-minute")
@pytest.mark.parametrize(
    ("first", "second"),
    [(None, [500, 800]), ([500, 800], None), ([500, 800], [400, 900]), ([500, 800], [600, 800])],
)
def test_a_window_whose_ticks_cannot_be_compared_keeps_the_processors_the_spoke_read(
    first: list[int] | None, second: list[int] | None
) -> None:
    from scripts.hive.spoke import Committed

    count = Committed()
    count.trailing(node_reading(0, first, 3.0))

    found = count.trailing(node_reading(60_000, second, 7.0))

    assert found is not None
    assert (found["used_cpus"], found["pod_load_since"]) == (7.0, 0)


@pytest.mark.feature("hive-start-without-launch-named")
def test_a_start_given_back_names_its_task_its_hive_and_its_reason(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission

    full = reading(cpus=16, load5=12.0, used_cpus=12.5)
    readings = iter([reading(), full])
    rig.spoke.measure = lambda: next(readings)

    assert rig.spoke.poll() == "retry"

    why = f"SpawnUnavailable: spawn refused: {admission.refusal(admission.room(full))}"
    expected = f"hive: start swarm=rig task={rig.event.key} hive=hive-a ended without a launch ({why})"
    assert capsys.readouterr().err.splitlines().count(expected) == 1


@pytest.mark.feature("hive-start-without-launch-named")
def test_a_start_asked_again_and_given_back_names_its_reason_once(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission

    unanswered = admission.Unanswered("no responders for 'slots.rig.hive-a'")
    rig.tasks.request.side_effect = [unanswered, RuntimeError("spawn unavailable: serena")]
    assert rig.spoke.poll() == "asked"
    assert "ended without a launch" not in capsys.readouterr().err

    assert rig.spoke.poll() == "retry"

    ended = [line for line in capsys.readouterr().err.splitlines() if "ended without a launch" in line]
    named = f"hive: start swarm=rig task={rig.event.key} hive=hive-a ended without a launch"
    assert ended == [f"{named} (RuntimeError: spawn unavailable: serena)"]


@pytest.mark.feature("hive-spoke-launch-time-room")
def test_a_launch_time_room_refusal_on_the_last_delivery_dead_letters_the_offer(rig: SimpleNamespace) -> None:
    full = reading(cpus=16, load5=12.0, used_cpus=12.5)
    readings = iter([reading(), full] * rig.config.policy.max_deliver)
    rig.spoke.measure = lambda: next(readings)

    assert rig.spoke.poll() == "retry"
    rig.clock.now = 10
    assert rig.spoke.poll() == "retry"
    rig.clock.now = 30
    assert rig.spoke.poll() == "dead"

    rig.runtime.spawn.assert_not_called()
    assert rig.tasks.reopen.call_args_list == [((rig.event,),)] * 2
    assert rig.tasks.dead_lettered.call_args_list == [((rig.event,),)]


@pytest.mark.feature("hive-spoke-own-claimed-leftover-asked-again")
def test_a_claim_its_own_ended_admission_wait_left_asks_the_hub_again_one_ask_timeout_later(
    rig: SimpleNamespace,
) -> None:
    from scripts.hive import account_slots

    pending = seed_pending(rig, {"owner": "hive-a", "state": "claimed"}, attempt=2)
    assert rig.queue.withdraw(lambda event: True) == 1
    rig.spoke.clock = lambda: rig.clock.now
    rig.clock.now = 5_000
    assert rig.spoke.poll() == "busy"
    rig.clock.now = 5_000 + account_slots.REQUEST_TIMEOUT_MS - 1
    assert rig.spoke.poll() == "busy"
    assert claim(rig) == {"owner": "hive-a", "state": "claimed"}
    rig.tasks.request.assert_not_called()
    rig.clock.now = 5_000 + account_slots.REQUEST_TIMEOUT_MS

    assert rig.spoke.poll() == "started"

    rig.tasks.request.assert_called_once_with(rig.event)
    rig.tasks.reopen.assert_not_called()
    rig.runtime.spawn.assert_called_once()
    assert claim(rig)["state"] == "started"
    assert pending.get(rig.spoke._pending_key).value == b"{}"


@pytest.mark.feature("hive-spoke-own-claimed-leftover-asked-again")
def test_a_new_pending_reservation_under_a_claimed_claim_restarts_the_admit_ask_timeout(
    rig: SimpleNamespace,
) -> None:
    import json

    from scripts.hive import account_slots

    pending = seed_pending(rig, {"owner": "hive-a", "state": "claimed"})
    assert rig.queue.withdraw(lambda event: True) == 1
    rig.spoke.clock = lambda: rig.clock.now
    rig.clock.now = 5_000
    assert rig.spoke.poll() == "busy"
    cleared = pending.update(rig.spoke._pending_key, b"{}", pending.get(rig.spoke._pending_key).revision)
    reserved = json.dumps({"event": rig.event.to_dict(), "attempt": 2}).encode()
    pending.update(rig.spoke._pending_key, reserved, cleared)
    rig.clock.now = 5_000 + account_slots.REQUEST_TIMEOUT_MS
    assert rig.spoke.poll() == "busy"
    rig.clock.now = 5_000 + 2 * account_slots.REQUEST_TIMEOUT_MS - 1
    assert rig.spoke.poll() == "busy"
    rig.tasks.request.assert_not_called()
    rig.clock.now = 5_000 + 2 * account_slots.REQUEST_TIMEOUT_MS

    assert rig.spoke.poll() == "started"

    rig.tasks.request.assert_called_once_with(rig.event)
    assert pending.get(rig.spoke._pending_key).value == b"{}"


@pytest.mark.feature("hive-spoke-own-claimed-leftover-asked-again")
@pytest.mark.parametrize(
    ("answer", "outcome", "state", "kept"),
    [
        ("held", "held", {"state": "ready"}, False),
        ("refused", "withdrawn", {"state": "withdrawn"}, False),
        ("unanswered", "asked", {"state": "asked", "owner": "hive-a"}, True),
    ],
)
def test_a_claim_its_own_ended_admission_wait_left_settles_like_an_asked_claim_on_the_repeat_ask(
    rig: SimpleNamespace, answer: str, outcome: str, state: dict[str, str], kept: bool
) -> None:
    import json

    from scripts.hive import account_slots, admission

    pending = seed_pending(rig, {"owner": "hive-a", "state": "claimed"})
    assert rig.queue.withdraw(lambda event: True) == 1
    rig.tasks.request.side_effect = [
        {
            "held": admission.Held("2 of 2 agents on the hive"),
            "refused": None,
            "unanswered": admission.Unanswered("no responders for 'slots.rig.hive-a'"),
        }[answer]
    ]
    rig.spoke.clock = lambda: rig.clock.now
    assert rig.spoke.poll() == "busy"
    rig.clock.now = account_slots.REQUEST_TIMEOUT_MS

    assert rig.spoke.poll() == outcome

    assert claim(rig) == state
    assert (json.loads(pending.get(rig.spoke._pending_key).value) != {}) is kept
    rig.tasks.request.assert_called_once_with(rig.event)
    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-spoke-own-claimed-leftover-asked-again")
def test_a_claimed_claim_another_hive_holds_keeps_the_spoke_busy_past_the_admit_ask_timeout(
    rig: SimpleNamespace,
) -> None:
    from scripts.hive import account_slots

    pending = seed_pending(rig, {"owner": "hive-b", "state": "claimed"})
    before = pending.get(rig.spoke._pending_key)
    rig.spoke.clock = lambda: rig.clock.now
    assert rig.spoke.poll() == "busy"
    rig.clock.now = account_slots.REQUEST_TIMEOUT_MS

    assert rig.spoke.poll() == "busy"

    assert claim(rig) == {"owner": "hive-b", "state": "claimed"}
    assert pending.get(rig.spoke._pending_key).revision == before.revision
    rig.tasks.request.assert_not_called()
    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("events-failed-launch-releases-admission")
@pytest.mark.parametrize("status", ["REFUSED", "AMBIGUOUS", "UNSUPPORTED"])
def test_a_launch_failed_on_a_harness_steers_its_task_off_that_harness(rig, status):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    failed = Outcome("spawn", Status[status], "local", {"harness": "codex"}, detail="launch failed")
    rig.runtime.spawn.side_effect = [failed, rig.runtime.spawn.return_value]

    assert rig.spoke.poll() == "retry"

    rig.tasks.failed.assert_called_once_with(rig.event, "codex", "launch failed")
    rig.tasks.reopen.assert_called_once_with(rig.event)
    assert rig.tasks.method_calls[-2:] == [
        ("failed", (rig.event, "codex", "launch failed"), {}),
        ("reopen", (rig.event,), {}),
    ]
    rig.clock.now = 10
    assert rig.spoke.poll() == "started"
    rig.tasks.failed.assert_called_once()


def test_a_launch_waiting_for_room_reports_no_failure(rig):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", {"harness": "codex"}, "no room")

    assert rig.spoke.poll() == "retry"

    rig.tasks.failed.assert_not_called()


@pytest.mark.feature("hub-holds-task-after-spawn-refusal")
def test_a_refused_spawn_gives_its_claim_back_with_the_refusal(rig: SimpleNamespace) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    refusal = "no claude account has placeable quota seats"
    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail=refusal)

    assert rig.spoke.poll() == "retry"

    rig.tasks.reopen.assert_called_once_with(rig.event, refusal)
    rig.tasks.failed.assert_not_called()


@pytest.mark.feature("hive-holds-task-after-unsupported-spawn")
def test_an_unsupported_spawn_gives_its_claim_back_with_its_detail(rig: SimpleNamespace) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    detail = "unsupported transfer: saved effort is outside the current swarm range"
    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNSUPPORTED, "local", detail=detail)

    assert rig.spoke.poll() == "retry"

    rig.tasks.reopen.assert_called_once_with(rig.event, detail)
    rig.tasks.failed.assert_not_called()


@pytest.mark.feature("hive-holds-task-after-unsupported-spawn")
@pytest.mark.parametrize("status", ["refused", "ambiguous"])
def test_another_failed_spawn_reports_its_failure_and_gives_its_claim_back_unnamed(
    rig: SimpleNamespace, status: str
) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status(status), "local", detail="launch failed")

    assert rig.spoke.poll() == "retry"

    rig.tasks.failed.assert_called_once_with(rig.event, "", "launch failed")
    rig.tasks.reopen.assert_called_once_with(rig.event)


@pytest.mark.parametrize("value", [None, {"pane_id": "w1:p1"}])
def test_a_launch_failure_naming_no_harness_is_reported_without_one(rig, value):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status.REFUSED, "local", value, detail="launch failed")

    assert rig.spoke.poll() == "retry"

    rig.tasks.failed.assert_called_once_with(rig.event, "", "launch failed")


def test_a_master_spoke_takes_a_failure_report_without_acting_on_it():
    from scripts.hive.workstation import MasterTasks

    assert MasterTasks(Mock()).failed(Mock(), "codex", "launch failed") is None


def test_a_publication_retry_reuses_the_started_execution_after_a_spoke_restart(rig):
    from scripts.hive.spoke import Spoke

    published = []
    real_publish = rig.bus.events.publish

    def publish(subject, event):
        published.append((subject, event))
        if len(published) == 1:
            raise RuntimeError("publish unavailable")
        return real_publish(subject, event)

    rig.bus.events.publish = publish
    assert rig.spoke.poll() == "retry"
    assert rig.queue.take(0) is None
    rig.clock.now = 10
    restarted = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, reading)
    assert restarted.poll() == "started"
    rig.runtime.spawn.assert_called_once_with(
        replace(rig.request, task={**rig.request.task, "claim_fence": ANY, "account_slot_hive": "hive-a"})
    )
    rig.tasks.request.assert_called_once_with(rig.event)
    rig.tasks.reopen.assert_not_called()
    assert published[0] == published[1]
    assert rig.queue.take(0) is None


def test_the_final_failed_attempt_is_dead_lettered_and_reopened_before_term(rig):
    from dataclasses import replace

    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="no room")
    observed = []
    real_publish = rig.bus.dead.publish
    real_take = rig.queue.take

    def publish(subject, event):
        observed.append("dead")
        return real_publish(subject, event)

    def take(timeout_ms):
        delivery = real_take(timeout_ms)
        if delivery is not None:
            real_term = delivery.term

            def term():
                observed.append("term")
                real_term()

            delivery.term = term
        return delivery

    rig.bus.dead.publish = publish
    rig.queue.take = take
    rig.tasks.reopen.side_effect = lambda event, refused: observed.append("reopen")
    rig.tasks.dead_lettered.side_effect = lambda event: observed.append("dead_lettered")
    assert rig.spoke.poll() == "retry"
    rig.clock.now = 10
    assert rig.spoke.poll() == "retry"
    rig.clock.now = 30
    assert rig.spoke.poll() == "dead"
    assert observed == ["reopen", "reopen", "dead", "dead_lettered", "term"]
    assert rig.tasks.reopen.call_args_list == [((rig.event, "no room"),)] * 2
    assert rig.tasks.dead_lettered.call_args_list == [((rig.event,),)]
    letters = rig.bus.dead.consumer("audit", "dead.>").fetch(10, 0)
    assert len(letters) == 1
    letter = letters[0].event
    assert letter.type == "dead_lettered"
    assert letter.cause == rig.event.id
    assert letter.data["event"] == rig.event.to_dict()
    assert letter.data["attempts"] == 3
    assert letter.data["source"] == "swarm.rig.ready.eng"
    letters[0].ack()
    assert real_take(0) is None
    duplicate = replace(rig.event, id="duplicate-after-dead")
    rig.queue.offer(duplicate)
    assert rig.spoke.poll() == "dead"
    assert rig.runtime.spawn.call_count == 3
    assert rig.tasks.reopen.call_count == 2
    assert rig.tasks.dead_lettered.call_args_list == [((rig.event,),), ((duplicate,),)]
    assert rig.bus.dead.consumer("audit", "dead.>").fetch(10, 0) == []


@pytest.mark.feature("dead-offer-generation")
def test_an_offer_meeting_a_dead_claim_asks_the_hub_to_advance_its_generation_before_term(
    rig: SimpleNamespace,
) -> None:
    import json

    from scripts.hive.spoke import claim_key

    rig.bus.state("spoke-work").create(claim_key(rig.event), json.dumps({"state": "dead"}).encode())
    rig.tasks.dead_lettered.side_effect = RuntimeError("hub unavailable")

    assert rig.spoke.poll() == "retry"
    rig.tasks.dead_lettered.side_effect = None
    rig.clock.now = 10
    assert rig.spoke.poll() == "dead"

    assert rig.tasks.dead_lettered.call_args_list == [((rig.event,),)] * 2
    rig.tasks.reopen.assert_not_called()
    rig.tasks.request.assert_not_called()
    rig.runtime.spawn.assert_not_called()
    assert rig.queue.take(0) is None
    assert claim(rig) == {"state": "dead"}


@pytest.mark.feature("withdrawn-offer-asked-again")
def test_an_offer_meeting_a_withdrawn_claim_asks_the_hub_again_and_launches_once_admitted(rig: SimpleNamespace) -> None:
    import json

    from scripts.hive.spoke import claim_key

    rig.bus.state("spoke-work").create(claim_key(rig.event), json.dumps({"state": "withdrawn"}).encode())

    assert rig.spoke.poll() == "started"

    rig.tasks.request.assert_called_once_with(rig.event)
    rig.tasks.dead_lettered.assert_not_called()
    rig.tasks.reopen.assert_not_called()
    rig.runtime.spawn.assert_called_once()
    assert claim(rig)["state"] == "started"


def test_the_spoke_claim_and_launch_work_with_the_real_nats_backend(tmp_path):
    from scripts.events import nats
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hive import buckets
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status
    from tests.events import nats_server

    with nats_server.running(tmp_path / "nats") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        buckets.provision(bus)
        spoke_bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=False))
        try:
            config = SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a")
            tasks, runtime = Mock(), Mock()
            tasks.request.return_value = SpawnRequest(
                config.swarm,
                "eng",
                "agent-a",
                {"id": "task-a", "execution_id": "execution-a", "execution_generation": 7, "claim_generation": 3},
            )
            runtime.spawn.return_value = Outcome(
                "spawn",
                Status.OK,
                "local",
                SimpleNamespace(pane_id="pane-a", harness="claude", account="slot-a", launched_at=0),
            )
            queue = bus.queue("swarm.rig.ready.eng", config.policy)
            queue.offer(
                Envelope(
                    "nats-ready",
                    "task.ready",
                    "rig",
                    "task",
                    "task-a",
                    0,
                    12,
                    "readiness",
                    {"lane": "eng", "generation": 0, "quota": {}},
                )
            )
            spoke = Spoke(config, spoke_bus, runtime, tasks, reading)
            assert spoke.poll(500) == "started"
            runtime.spawn.assert_called_once_with(
                replace(
                    tasks.request.return_value,
                    task={**tasks.request.return_value.task, "claim_fence": ANY, "account_slot_hive": "hive-a"},
                )
            )
            found = bus.events.consumer("audit", "swarm.rig.execution.started").fetch(1, 500)
            assert len(found) == 1
            assert found[0].event.key == "execution-a"
            assert found[0].event.version == 7
            assert queue.take(10) is None
        finally:
            spoke_bus.close()
            bus.close()


@pytest.mark.parametrize("boundary", ["started", "dead", "dead_lettered"])
def test_completion_survives_the_queue_attempt_cap_and_loss_of_admission(rig, boundary):
    from scripts.hive.spoke import Spoke
    from scripts.swarm_v2.runtime.base import Outcome, Status

    if boundary != "started":
        rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="no room")
    target = rig.bus.events if boundary == "started" else rig.bus.dead
    real_publish = target.publish
    if boundary == "dead_lettered":
        rig.tasks.dead_lettered.side_effect = RuntimeError("ledger unavailable")
    else:
        target.publish = Mock(side_effect=RuntimeError("bus unavailable"))
    for now in (0, 10, 30):
        rig.clock.now = now
        assert rig.spoke.poll() == "retry"
    target.publish = real_publish
    for _ in range(rig.config.policy.max_deliver):
        rig.clock.now += rig.config.policy.ack_wait_ms
        delivery = rig.queue.take(0)
        if delivery is not None:
            delivery.nak(0)
    assert rig.queue.take(0) is None
    rig.tasks.dead_lettered.side_effect = None
    restarted = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, lambda: None)
    assert restarted.poll() == ("started" if boundary == "started" else "dead")
    if boundary == "started":
        rig.runtime.spawn.assert_called_once_with(
            replace(rig.request, task={**rig.request.task, "claim_fence": ANY, "account_slot_hive": "hive-a"})
        )
        rig.tasks.reopen.assert_not_called()
        rig.tasks.dead_lettered.assert_not_called()
    else:
        assert rig.runtime.spawn.call_count == 3
        assert rig.tasks.dead_lettered.call_args.args == (rig.event,)


def test_a_restarted_spoke_relaunches_its_own_ambiguous_spawn_under_a_new_claim_fence(rig):
    import json

    from scripts.hive.spoke import Spoke, claim_key

    def spawn(request):
        entry = rig.bus.state("spoke-work").get(claim_key(rig.event))
        intent = json.loads(entry.value)
        assert intent["state"] == "launching"
        assert intent["name"] == request.name
        raise RuntimeError("spawn response lost")

    rig.runtime.spawn.side_effect = spawn
    assert rig.spoke.poll() == "retry"
    rig.clock.now = 10
    restarted = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, reading)
    rig.runtime.spawn.side_effect = None
    assert restarted.poll() == "started"
    first, second = (call.args[0].task["claim_fence"] for call in rig.runtime.spawn.call_args_list)
    assert second["key"] == first["key"]
    assert second["revision"] > first["revision"]
    assert claim(rig)["state"] == "started"
    assert all(call.args[0].task["account_slot_hive"] == "hive-a" for call in rig.runtime.spawn.call_args_list)
    rig.tasks.reopen.assert_called_once_with(rig.event)


def test_pending_publication_is_recovered_before_taking_new_work_from_a_busy_lane(rig):
    from dataclasses import replace

    real_publish = rig.bus.events.publish
    rig.bus.events.publish = Mock(side_effect=RuntimeError("bus unavailable"))
    assert rig.spoke.poll() == "retry"
    for index in range(4):
        rig.queue.offer(replace(rig.event, id=f"offer-{index}", key=f"new-{index}"))
        rig.clock.now += 10
        assert rig.spoke.poll() == "retry"
    rig.runtime.spawn.assert_called_once_with(
        replace(rig.request, task={**rig.request.task, "claim_fence": ANY, "account_slot_hive": "hive-a"})
    )
    rig.tasks.reopen.assert_not_called()
    rig.tasks.launched.assert_not_called()
    rig.bus.events.publish = real_publish
    assert rig.spoke.poll() == "started"
    assert rig.tasks.launched.call_args_list[0].args[0] == rig.event
    assert rig.spoke.poll() == "started"
    assert rig.runtime.spawn.call_count == 2
    rig.tasks.reopen.assert_not_called()


def test_default_admission_reuses_the_previous_cpu_sample_before_taking_again(monkeypatch):
    from scripts.hive import spoke

    first = reading(pod_cpu_usec=10, measured_at=1234)
    busy = reading(pod_cpu_usec=20, measured_at=5678, pod_cpus=1, pod_load=1)
    samples = []

    def measure(now_ms, *, previous=None):
        samples.append((now_ms, previous))
        return first if previous is None else busy

    monkeypatch.setattr(spoke.headroom, "measure", measure)
    monkeypatch.setattr(spoke, "time", SimpleNamespace(time_ns=Mock(side_effect=[1_234_000_000, 5_678_000_000])))
    bus = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.return_value.take.return_value = None
    worker = spoke.Spoke(spoke.SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a"), bus, Mock(), Mock())
    assert worker.poll() == "empty"
    assert worker.poll() == "held"
    assert samples == [(1234, None), (5678, first)]
    assert all(type(now_ms) is int for now_ms, _ in samples)
    bus.queue.assert_called_once_with("swarm.rig.ready.eng", worker.config.policy)


def claim(rig):
    import json

    from scripts.hive.spoke import claim_key

    return json.loads(rig.bus.state("spoke-work").get(claim_key(rig.event)).value)


def seed_pending(rig, state, attempt=1):
    import json

    from scripts.hive.spoke import claim_key

    rig.bus.state("spoke-work").create(claim_key(rig.event), json.dumps(state).encode())
    pending = rig.bus.state("spoke-pending")
    pending.create(rig.spoke._pending_key, json.dumps({"event": rig.event.to_dict(), "attempt": attempt}).encode())
    return pending


@pytest.mark.parametrize("boundary", ["queue", "take"])
def test_one_remaining_admission_slot_takes_without_waiting_and_reports_queue_failures(monkeypatch, boundary):
    from scripts.hive import spoke

    bus = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    bus.queue.return_value.take.return_value = None
    monkeypatch.setattr(spoke.admission, "room", lambda value, **_: SimpleNamespace(room=1))
    worker = spoke.Spoke(spoke.SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a"), bus, Mock(), Mock(), reading)
    assert worker.poll() == "empty"
    bus.queue.return_value.take.assert_called_once_with(0)
    target = bus.queue if boundary == "queue" else bus.queue.return_value.take
    target.side_effect = RuntimeError("unavailable")
    assert worker.poll() == "retry"


@pytest.mark.parametrize("boundary", ["queue", "presence"])
def test_a_failed_poll_is_logged_with_its_swarm_lane_and_error(monkeypatch, capsys, boundary):
    from scripts.hive import spoke

    bus = Mock()
    bus.for_swarm.return_value = bus
    bus.state.return_value.get.return_value = None
    monkeypatch.setattr(spoke.admission, "room", lambda value, **_: SimpleNamespace(room=1))
    if boundary == "queue":
        bus.queue.side_effect = RuntimeError("unavailable")
    else:
        monkeypatch.setattr(spoke.presence, "Heartbeat", Mock(side_effect=RuntimeError("unavailable")))
    worker = spoke.Spoke(spoke.SpokeConfig(SimpleNamespace(slug="rig"), "eng", "hive-a"), bus, Mock(), Mock(), reading)

    assert worker.poll() == "retry"
    assert "hive spoke for swarm rig lane eng poll failed (RuntimeError: unavailable)" in capsys.readouterr().err


def test_a_refused_spawn_is_logged_with_the_runtime_status_and_detail(rig, capsys):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="no room")
    assert rig.spoke.poll() == "retry"
    assert "poll failed (SpawnUnavailable: spawn unavailable: no room)" in capsys.readouterr().err


def test_failed_work_and_a_failed_attempt_check_are_logged_before_the_nack(rig, capsys):
    from unittest.mock import PropertyMock

    rig.tasks.request.side_effect = [RuntimeError("unavailable"), rig.request]
    assert rig.spoke.poll() == "retry"
    assert "poll failed (RuntimeError: unavailable)" in capsys.readouterr().err

    delivery = Mock()
    type(delivery).attempt = PropertyMock(side_effect=[RuntimeError("attempt unreadable"), 1])
    assert rig.spoke._retry(delivery) == "retry"
    delivery.nak.assert_called_once()
    assert "poll failed (RuntimeError: attempt unreadable)" in capsys.readouterr().err


def test_claim_and_pending_ownership_are_visible_before_request_loading(rig):
    from scripts.hive.spoke import Spoke

    seed_pending(rig, {"state": "ready"})
    observed = []
    other = Spoke(rig.config, rig.bus, Mock(), Mock(), Mock(side_effect=AssertionError("must not measure")))

    def request(event):
        observed.append((claim(rig), other.poll()))
        return rig.request

    rig.tasks.request.side_effect = request
    assert rig.spoke.poll() == "started"
    assert observed == [({"owner": "hive-a", "state": "claimed", "at": ANY}, "busy")]


@pytest.mark.parametrize("field", ["hive", "lane", "swarm"])
def test_pending_completion_is_isolated_between_spokes(rig, field):
    from dataclasses import replace

    from scripts.hive.spoke import Spoke
    from scripts.swarm.readiness import queue_name

    real_publish = rig.bus.events.publish

    def publish(subject, event):
        if event.data["task"] == rig.event.key:
            raise RuntimeError("publication unavailable")
        return real_publish(subject, event)

    rig.bus.events.publish = publish
    assert rig.spoke.poll() == "retry"
    value = {"hive": "other", "lane": "ci", "swarm": SimpleNamespace(slug="other")}[field]
    config = replace(rig.config, **{field: value})
    ready = replace(rig.event, id="other-ready", key="task-b", swarm=config.swarm.slug)
    rig.bus.queue(queue_name(config.swarm.slug, config.lane), config.policy).offer(ready)
    other = Spoke(config, rig.bus, rig.runtime, rig.tasks, reading)
    assert other.poll() == "started"
    assert rig.runtime.spawn.call_count == 2


def test_competing_claim_creation_is_nacked_for_the_claim_wait(rig):
    from scripts.events.bus import StateConflict

    claims = rig.bus.state("spoke-work")
    real_create = claims.create
    claims.create = Mock(side_effect=StateConflict)
    assert rig.spoke.poll() == "busy"
    rig.tasks.request.assert_not_called()
    assert rig.queue.take(0) is None
    claims.create = real_create
    rig.clock.now = rig.config.policy.ack_wait_ms - 1
    assert rig.spoke.poll() == "empty"
    rig.clock.now += 1
    assert rig.spoke.poll() == "started"


def test_failed_pending_reservation_releases_the_task_claim_for_retry(rig):
    pending = rig.bus.state("spoke-pending")
    real_create = pending.create
    pending.create = Mock(side_effect=RuntimeError("unavailable"))
    assert rig.spoke.poll() == "retry"
    assert claim(rig) == {"state": "ready"}
    rig.runtime.spawn.assert_not_called()
    pending.create = real_create
    rig.clock.now = 10
    assert rig.spoke.poll() == "started"


def test_known_failed_launch_releases_its_pending_reservation_by_revision(rig):
    import json

    pending = rig.bus.state("spoke-pending")
    pending.update = Mock(wraps=pending.update)
    reserved = []

    def request(event):
        reserved.append(pending.get(rig.spoke._pending_key).revision)
        raise RuntimeError("unavailable")

    rig.tasks.request.side_effect = request
    assert rig.spoke.poll() == "retry"
    assert json.loads(pending.get(rig.spoke._pending_key).value) == {}
    pending.update.assert_called_once_with(rig.spoke._pending_key, b"{}", reserved[0])


@pytest.mark.parametrize("attempt", [1, 3])
def test_ready_recovery_retries_below_the_cap_and_reopens_at_the_cap(rig, attempt):
    pending = seed_pending(rig, {"state": "ready"}, attempt)
    rig.spoke.measure = lambda: None
    if attempt == 1:
        assert rig.spoke.poll() == "held"
        rig.tasks.reopen.assert_not_called()
    else:
        assert rig.spoke.poll() == "dead"
        rig.runtime.spawn.assert_not_called()
        rig.tasks.reopen.assert_not_called()
        rig.tasks.dead_lettered.assert_called_once_with(rig.event)
        letter = rig.bus.dead.consumer("audit", "dead.>").fetch(1, 0)[0].event
        assert letter.data["attempts"] == 3
    assert pending.get(rig.spoke._pending_key).value == b"{}"


@pytest.mark.feature("events-failed-launch-releases-admission")
@pytest.mark.parametrize("attempt", [1, 3])
def test_own_launching_recovery_releases_the_claim_and_takes_new_work(rig, attempt):
    pending = seed_pending(rig, {"state": "launching", "owner": "hive-a", "name": "agent-a"}, attempt)
    rig.spoke.measure = lambda: None
    if attempt == 1:
        assert rig.spoke.poll() == "held"
        assert claim(rig) == {"state": "ready"}
        rig.tasks.reopen.assert_called_once_with(rig.event)
    else:
        assert rig.spoke.poll() == "dead"
        assert claim(rig) == {"state": "dead"}
        rig.tasks.reopen.assert_not_called()
        rig.tasks.dead_lettered.assert_called_once_with(rig.event)
    assert pending.get(rig.spoke._pending_key).value == b"{}"
    rig.runtime.spawn.assert_not_called()


@pytest.mark.parametrize("leftover", ["agent-a", None])
def test_own_launching_recovery_ends_a_leftover_agent_in_the_same_pass(rig, leftover):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    pending = seed_pending(rig, {"state": "launching", "owner": "hive-a", "name": "agent-a"})
    rig.spoke.measure = lambda: None
    rig.runtime.find.return_value = Outcome("find", Status.OK, "local", leftover)
    rig.runtime.reap.return_value = Outcome("reap", Status.OK, "local")
    assert rig.spoke.poll() == "held"
    rig.runtime.find.assert_called_once_with("agent-a")
    if leftover:
        rig.runtime.reap.assert_called_once_with("agent-a")
    else:
        rig.runtime.reap.assert_not_called()
    assert claim(rig) == {"state": "ready"}
    assert pending.get(rig.spoke._pending_key).value == b"{}"
    rig.runtime.spawn.assert_not_called()


@pytest.mark.parametrize("refused", ["find", "reap"])
def test_own_launching_recovery_keeps_the_claim_while_a_leftover_agent_cannot_be_ended(rig, refused):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    state = {"state": "launching", "owner": "hive-a", "name": "agent-a"}
    pending = seed_pending(rig, state)
    before = pending.get(rig.spoke._pending_key)
    found = Status.UNAVAILABLE if refused == "find" else Status.OK
    rig.runtime.find.return_value = Outcome("find", found, "local", "agent-a")
    rig.runtime.reap.return_value = Outcome("reap", Status.REFUSED, "local")
    rig.spoke.measure = Mock(side_effect=AssertionError("must not measure"))
    assert rig.spoke.poll() == "uncertain"
    assert claim(rig) == state
    assert pending.get(rig.spoke._pending_key).revision == before.revision
    rig.runtime.spawn.assert_not_called()


def test_uncertain_recovery_retains_ownership_and_does_not_measure_or_take(rig):
    pending = seed_pending(rig, {"state": "launching", "owner": "hive-b", "name": "agent-a"})
    before = pending.get(rig.spoke._pending_key)
    rig.spoke.measure = Mock(side_effect=AssertionError("must not measure"))
    rig.queue.take = Mock(wraps=rig.queue.take)
    assert rig.spoke.poll() == "uncertain"
    assert pending.get(rig.spoke._pending_key) == before
    rig.queue.take.assert_not_called()
    rig.runtime.spawn.assert_not_called()


def test_another_spoke_does_not_restart_an_uncertain_launch(rig):
    import json

    from scripts.hive.spoke import claim_key

    rig.bus.state("spoke-work").create(claim_key(rig.event), json.dumps({"state": "launching"}).encode())
    assert rig.spoke.poll() == "uncertain"
    assert rig.queue.take(0) is None
    rig.clock.now = rig.config.policy.ack_wait_ms - 1
    assert rig.spoke.poll() == "empty"
    rig.runtime.spawn.assert_not_called()


def test_another_spoke_finishes_a_pending_dead_letter_without_a_local_pending_record(rig):
    import json

    from scripts.events.dead import dead_letter
    from scripts.hive.spoke import claim_key

    letter = dead_letter(rig.event, "swarm.rig.ready.eng", 3)
    rig.bus.state("spoke-work").create(
        claim_key(rig.event), json.dumps({"state": "dead_pending", "event": letter.to_dict()}).encode()
    )
    assert rig.spoke.poll() == "dead"
    rig.tasks.reopen.assert_not_called()
    rig.tasks.dead_lettered.assert_called_once_with(rig.event)
    rig.runtime.spawn.assert_not_called()
    assert rig.queue.take(0) is None


def test_completed_dead_work_does_not_repeat_recovery_on_a_held_spoke(rig):
    from scripts.swarm_v2.runtime.base import Outcome, Status

    rig.runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local")
    for now in (0, 10):
        rig.clock.now = now
        assert rig.spoke.poll() == "retry"
    rig.clock.now = 29
    assert rig.spoke.poll() == "empty"
    rig.clock.now = 30
    assert rig.spoke.poll() == "dead"
    assert rig.tasks.reopen.call_args_list == [((rig.event,),)] * 2
    assert rig.tasks.dead_lettered.call_args_list == [((rig.event,),)]
    rig.spoke.measure = lambda: None
    assert rig.spoke.poll() == "held"
    assert rig.tasks.reopen.call_count == 2
    assert rig.tasks.dead_lettered.call_count == 1


def test_ambiguous_launch_intent_keeps_owner_and_name_after_the_exception(rig):
    rig.runtime.spawn.side_effect = RuntimeError("response lost")
    assert rig.spoke.poll() == "retry"
    assert claim(rig) == {"state": "launching", "owner": "hive-a", "name": "agent-a"}


def test_started_event_uses_a_millisecond_wall_clock(rig, monkeypatch):
    from scripts.hive import spoke

    monkeypatch.setattr(spoke, "time", SimpleNamespace(time_ns=lambda: 1_234_567_890_123))
    assert rig.spoke.poll() == "started"
    event = rig.bus.events.consumer("audit", "swarm.rig.execution.started").fetch(1, 0)[0].event
    assert event.time == 1_234_567


@pytest.mark.feature("withdrawn-offer-asked-again")
def test_withdrawn_work_asks_the_hub_again_for_a_later_offer_of_its_generation(rig: SimpleNamespace) -> None:
    from dataclasses import replace

    rig.tasks.request.return_value = None
    assert rig.spoke.poll() == "withdrawn"
    assert claim(rig) == {"state": "withdrawn"}
    duplicate = replace(rig.event, id="withdrawn-duplicate")
    rig.queue.offer(duplicate)
    assert rig.spoke.poll() == "withdrawn"
    assert rig.tasks.request.call_args_list == [((rig.event,),), ((duplicate,),)]
    assert claim(rig) == {"state": "withdrawn"}


def test_spawned_agent_keeps_the_launch_claim_revision_after_started_publication(rig):
    from scripts.hive.spoke import claim_key

    assert rig.spoke.poll() == "started"
    request = rig.runtime.spawn.call_args.args[0]
    entry = rig.bus.state("spoke-work").get(claim_key(rig.event))
    import json

    state = json.loads(entry.value)
    assert request.task["claim_fence"] == {"key": claim_key(rig.event), "revision": state["claim_revision"]}
    assert entry.revision > state["claim_revision"]


@pytest.mark.parametrize("state", ["dead", "exited"])
def test_hive_observations_end_the_same_execution_the_spoke_started(rig: SimpleNamespace, state: str) -> None:
    from scripts.hive.execution_events import publish
    from scripts.hub import exits

    registry = SimpleNamespace(get=lambda swarm, execution: SimpleNamespace(hive="hive-a"))
    exits.serve(rig.bus, lambda: SimpleNamespace(execution_registry=registry))
    assert rig.spoke.poll() == "started"
    request = rig.runtime.spawn.call_args.args[0]
    report = {
        "observed_at": 1234,
        "executions": {
            "registered-execution": {
                "slug": "rig",
                "name": request.name,
                "generation": rig.request.task["execution_generation"],
                "pane": {"state": "working"},
            }
        },
    }
    publish(rig.bus, "hive-a", report)
    report["executions"]["registered-execution"]["pane"]["state"] = state
    publish(rig.bus, "hive-a", report)
    events = rig.bus.events.consumer("audit", "swarm.rig.execution.*").fetch(10, 0)
    assert [item.event.type for item in events] == ["execution.started", "execution.exited"]
    started, exited = [item.event for item in events]
    assert (exited.key, exited.version, exited.cause) == (started.key, started.version, started.id)
    assert exited.data == started.data
    assert exited.data["task_generation"] == rig.request.task["claim_generation"]
    assert exited.data["generation"] == rig.request.task["execution_generation"]
    assert {key: exited.data[key] for key in ("claim_key", "claim_revision")} == {
        "claim_key": request.task["claim_fence"]["key"],
        "claim_revision": request.task["claim_fence"]["revision"],
    }


def test_a_heartbeat_during_spawn_waits_for_the_canonical_started_envelope(rig):
    from scripts.hive.execution_events import publish

    outcome = rig.runtime.spawn.return_value
    report = {
        "observed_at": 1234,
        "executions": {
            "registered-execution": {
                "slug": "rig",
                "name": rig.request.name,
                "generation": rig.request.task["execution_generation"],
                "pane": {"state": "working"},
            }
        },
    }

    def spawn(request):
        publish(rig.bus, "hive-a", report)
        assert rig.bus.events.consumer("during-spawn", "swarm.rig.execution.*").fetch(10, 0) == []
        return outcome

    rig.runtime.spawn.side_effect = spawn
    assert rig.spoke.poll() == "started"
    publish(rig.bus, "hive-a", report)
    events = rig.bus.events.consumer("audit", "swarm.rig.execution.*").fetch(10, 0)
    assert len(events) == 1
    assert events[0].event.data["claim_revision"] == rig.runtime.spawn.call_args.args[0].task["claim_fence"]["revision"]


@pytest.mark.parametrize("missing", ["execution_id", "execution_generation", "claim_generation"])
def test_a_request_without_admitted_execution_identity_is_retried_without_spawning(rig, missing):
    task = dict(rig.request.task)
    del task[missing]
    rig.tasks.request.return_value = replace(rig.request, task=task)
    assert rig.spoke.poll() == "retry"
    rig.runtime.spawn.assert_not_called()
    assert claim(rig) == {"state": "ready"}


def test_poll_renews_presence_even_when_admission_holds_the_hive(rig, monkeypatch):
    import json

    from scripts.hive import spoke

    rig.spoke.measure = lambda: None
    monkeypatch.setattr(spoke.time, "time_ns", lambda: 1_234_000_000)
    assert rig.spoke.poll() == "held"
    store = rig.bus.state("hive-presence")
    first = store.get("hive-a")
    assert first is not None
    assert json.loads(first.value) == {"heartbeat_ms": 1234, "expires_ms": 46234}
    monkeypatch.setattr(spoke.time, "time_ns", lambda: 3_333_000_000)
    assert rig.spoke.poll() == "held"
    renewed = store.get("hive-a")
    assert renewed.revision > first.revision
    assert json.loads(renewed.value) == {"heartbeat_ms": 3333, "expires_ms": 48333}


@pytest.mark.feature("hub-admission-hive-asks-again")
@pytest.mark.parametrize("state", ["claimed", "launching", "asked"])
def test_lost_hive_work_redelivers_and_changes_the_old_claim_fence(rig, monkeypatch, state):
    import json

    from scripts.hive import spoke

    monkeypatch.setattr(spoke.time, "time_ns", lambda: rig.clock.now * 1_000_000)
    rig.bus.state("hive-presence").create("hive-lost", b'{"heartbeat_ms":0,"expires_ms":45000}')
    claims = rig.bus.state("spoke-work")
    key = spoke.claim_key(rig.event)
    old_revision = claims.create(key, json.dumps({"state": state, "owner": "hive-lost", "name": "old"}).encode())
    held = rig.queue.take(0)
    assert held.event == rig.event
    assert rig.spoke.poll() == "empty"
    rig.clock.now = 45000
    assert rig.spoke.poll() == "started"
    request = rig.runtime.spawn.call_args.args[0]
    assert request.task["claim_fence"]["revision"] > old_revision
    started = rig.bus.events.consumer("loss-audit", "swarm.rig.execution.started").fetch(1, 0)
    assert len(started) == 1
    assert started[0].event.data["hive"] == "hive-a"
    assert rig.queue.take(0) is None


@pytest.mark.feature("hub-admission-hive-asks-again")
@pytest.mark.parametrize("state", ["claimed", "launching", "asked"])
def test_a_fresh_hive_keeps_its_claim_until_presence_expires(rig, monkeypatch, state):
    import json

    from scripts.hive import spoke

    monkeypatch.setattr(spoke.time, "time_ns", lambda: 44_999_000_000)
    rig.bus.state("hive-presence").create("hive-live", b'{"heartbeat_ms":0,"expires_ms":45000}')
    store = rig.bus.state("spoke-work")
    value = json.dumps({"state": state, "owner": "hive-live"}).encode()
    revision = store.create(spoke.claim_key(rig.event), value)
    held = json.dumps({"event": rig.event.to_dict(), "attempt": 1}).encode()
    rig.bus.state("spoke-pending").create(spoke.reservation_key(["rig", "eng", "hive-live"], ""), held)
    assert rig.spoke.poll() == ("uncertain" if state == "launching" else "busy")
    assert store.get(spoke.claim_key(rig.event)).revision == revision
    rig.runtime.spawn.assert_not_called()


@pytest.mark.parametrize("state", ["exiting", "exited"])
def test_a_redelivered_offer_for_an_exiting_claim_is_nacked_busy(rig, state):
    import json

    from scripts.hive import spoke

    store = rig.bus.state("spoke-work")
    revision = store.create(spoke.claim_key(rig.event), json.dumps({"state": state, "owner": "hive-a"}).encode())
    assert rig.spoke.poll() == "busy"
    assert store.get(spoke.claim_key(rig.event)).revision == revision
    rig.tasks.request.assert_not_called()
    rig.runtime.spawn.assert_not_called()
    assert rig.queue.take(0) is None
    rig.clock.now = rig.config.policy.ack_wait_ms
    assert rig.spoke.poll() == "busy"


@pytest.mark.parametrize("state", ["claimed", "launching"])
def test_nats_redelivers_lost_hive_work_to_a_second_hive(tmp_path, rig, monkeypatch, state):
    import json

    from scripts.events import nats
    from scripts.events.bus import StateConflict
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.hive import spoke
    from tests.events import nats_server

    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(spoke.time, "time_ns", lambda: clock.now * 1_000_000)
    policy = QueuePolicy(ack_wait_ms=50, max_deliver=10)
    with nats_server.running(tmp_path / "nats-loss") as url:
        config = BusConfig(backend="nats", url=url)
        old_bus, new_bus = nats.open_bus(config), nats.open_bus(config)
        try:
            old_config = replace(rig.config, hive="hive-lost", policy=policy)
            old = spoke.Spoke(old_config, old_bus, Mock(), rig.tasks, reading)
            assert old.poll() == "empty"
            queue = old_bus.queue("swarm.rig.ready.eng", policy)
            queue.offer(rig.event)
            delivery = queue.take(500)
            assert delivery is not None
            key = spoke.claim_key(rig.event)
            revision = old_bus.state("spoke-work").create(
                key, json.dumps({"state": state, "owner": "hive-lost", "name": "old"}).encode()
            )
            old_bus.close()
            clock.now = 45000
            survivor = spoke.Spoke(replace(rig.config, policy=policy), new_bus, rig.runtime, rig.tasks, reading)
            outcomes = []
            for _ in range(10):
                outcomes.append(survivor.poll(500))
                if outcomes[-1] == "started":
                    break
            assert outcomes[-1] == "started", outcomes
            rig.runtime.spawn.assert_called_once()
            request = rig.runtime.spawn.call_args.args[0]
            assert request.task["claim_fence"]["revision"] > revision
            assert json.loads(new_bus.state("hive-presence").get("hive-a").value) == {
                "heartbeat_ms": 45000,
                "expires_ms": 90000,
            }
            with pytest.raises(StateConflict):
                new_bus.state("spoke-work").update(key, b'{"state":"started"}', revision)
            assert new_bus.queue("swarm.rig.ready.eng", policy).take(50) is None
        finally:
            old_bus.close()
            new_bus.close()


def test_a_spoke_settles_its_own_launch_after_nats_drops_mid_launch_and_takes_new_work(tmp_path, rig):
    import contextlib
    import json
    import subprocess

    from scripts.events import nats
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.hive import spoke
    from tests.events import nats_server
    from tests.held_port import held_port

    policy = QueuePolicy(ack_wait_ms=200, max_deliver=10)
    port = held_port()
    command = [nats_server.binary(), "-js", "-a", "127.0.0.1", "-p", str(port), "-sd", str(tmp_path / "store")]
    config = BusConfig(backend="nats", url=f"nats://127.0.0.1:{port}")
    hive = replace(rig.config, policy=policy)
    servers, buses = [], []

    def start():
        servers.append(subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        nats_server.wait_listening(port, servers[-1])
        buses.append(nats.open_bus(config))
        return buses[-1]

    try:
        before = start()
        dropped = spoke.Spoke(hive, before, rig.runtime, rig.tasks, reading)
        assert dropped.poll() == "empty"
        before.queue("swarm.rig.ready.eng", policy).offer(rig.event)
        launched = rig.runtime.spawn.return_value

        def spawn(request):
            servers[-1].kill()
            servers[-1].wait(10)
            return launched

        rig.runtime.spawn.side_effect = spawn
        assert dropped.poll(500) == "retry"
        rig.runtime.spawn.side_effect = None
        with contextlib.suppress(TypeError):
            before.close()
        after = start()
        key = spoke.claim_key(rig.event)
        stranded = after.state("spoke-work").get(key)
        assert json.loads(stranded.value) == {"state": "launching", "owner": "hive-a", "name": "agent-a"}
        after.queue("swarm.rig.ready.eng", policy).offer(replace(rig.event, id="ready-b", key="task-b"))
        recovered = spoke.Spoke(hive, after, rig.runtime, rig.tasks, reading)
        outcomes = []
        for _ in range(20):
            outcomes.append(recovered.poll(500))
            if outcomes.count("started") == 2:
                break
        assert outcomes.count("started") == 2, outcomes
        assert "uncertain" not in outcomes
        assert json.loads(after.state("spoke-work").get(key).value)["state"] == "started"
        assert json.loads(after.state("spoke-pending").get(recovered._pending_key).value) == {}
        fences = [call.args[0].task["claim_fence"] for call in rig.runtime.spawn.call_args_list[1:]]
        assert {fence["key"] for fence in fences} == {key, spoke.claim_key(replace(rig.event, key="task-b"))}
        assert all(fence["revision"] > stranded.revision for fence in fences if fence["key"] == key)
    finally:
        for bus in buses:
            with contextlib.suppress(Exception):
                bus.close()
        for server in servers:
            server.terminate()
            server.wait(10)


def test_presence_is_renewed_before_pending_recovery_even_without_admission(rig):
    import json

    seed_pending(rig, {"state": "launching"})
    rig.spoke.measure = Mock(side_effect=AssertionError("must recover first"))
    rig.spoke.clock = lambda: 777
    assert rig.spoke.poll() == "uncertain"
    assert json.loads(rig.bus.state("hive-presence").get("hive-a").value) == {
        "heartbeat_ms": 777,
        "expires_ms": 45777,
    }
    rig.spoke.measure.assert_not_called()


def test_a_presence_write_failure_prevents_taking_or_launching_work(rig, monkeypatch):
    write = Mock(side_effect=RuntimeError("store unavailable"))
    monkeypatch.setattr(rig.bus.state("hive-presence"), "create", write)
    rig.spoke._recover = Mock(side_effect=AssertionError("presence must succeed first"))
    assert rig.spoke.poll() == "retry"
    rig.spoke._recover.assert_not_called()
    rig.runtime.spawn.assert_not_called()
    assert rig.queue.take(0).event == rig.event


def test_a_racing_takeover_cannot_launch_after_losing_the_claim_revision(rig, monkeypatch):
    import json

    from scripts.events.bus import StateConflict
    from scripts.hive import spoke

    rig.spoke.clock = lambda: 45000
    rig.bus.state("hive-presence").create("hive-lost", b'{"heartbeat_ms":0,"expires_ms":45000}')
    claims = rig.bus.state("spoke-work")
    key = spoke.claim_key(rig.event)
    old = claims.create(key, json.dumps({"state": "launching", "owner": "hive-lost"}).encode())
    update = Mock(side_effect=StateConflict)
    monkeypatch.setattr(claims, "update", update)
    assert rig.spoke.poll() == "busy"
    mark = json.dumps({"owner": "hive-a", "state": "claimed", "at": 45000}).encode()
    update.assert_called_once_with(key, mark, old)
    rig.runtime.spawn.assert_not_called()


def test_an_injected_clock_controls_the_presence_timestamp(rig):
    import json

    from scripts.hive.spoke import Spoke

    spoke = Spoke(rig.config, rig.bus, rig.runtime, rig.tasks, lambda: None, clock=lambda: 8765)
    assert spoke.poll() == "held"
    assert json.loads(rig.bus.state("hive-presence").get("hive-a").value) == {
        "heartbeat_ms": 8765,
        "expires_ms": 53765,
    }


def test_presence_keeps_renewing_while_the_runtime_blocks(rig, monkeypatch):
    import threading

    from scripts.hive import presence

    renewed = threading.Event()
    original = presence.beat
    clock = SimpleNamespace(now=0)
    rig.spoke.clock = lambda: clock.now

    def beat(bus, hive, at_ms):
        revision = original(bus, hive, at_ms)
        if at_ms == 45000:
            renewed.set()
        return revision

    def spawn(request):
        clock.now = 45000
        assert renewed.wait(2), "heartbeat stopped during a blocking launch"
        assert presence.lost(rig.bus, "hive-a", clock.now) is False
        return outcome

    outcome = rig.runtime.spawn.return_value
    monkeypatch.setattr(presence, "beat", beat)
    monkeypatch.setattr(presence, "BEAT_SECONDS", 0.001, raising=False)
    rig.runtime.spawn.side_effect = spawn
    assert rig.spoke.poll() == "started"
    rig.runtime.spawn.assert_called_once()


def test_failed_renewal_during_request_loading_prevents_spawn_and_releases_claim(rig, monkeypatch):
    import json
    import threading

    from scripts.hive import presence, spoke

    failed = threading.Event()
    original = presence.beat
    failure = RuntimeError("presence lost")
    workers = []

    def beat(bus, hive, at_ms):
        if loading.is_set():
            workers.append(threading.current_thread())
            failed.set()
            raise failure
        return original(bus, hive, at_ms)

    def request(event):
        loading.set()
        assert failed.wait(2)
        workers[0].join(2)
        assert not workers[0].is_alive()
        return rig.request

    loading = threading.Event()
    rig.tasks.request.side_effect = request
    monkeypatch.setattr(presence, "BEAT_SECONDS", 0.001)
    monkeypatch.setattr(presence, "beat", beat)
    assert rig.spoke.poll() == "retry"
    rig.runtime.spawn.assert_not_called()
    assert json.loads(rig.bus.state("spoke-work").get(spoke.claim_key(rig.event)).value) == {"state": "ready"}


def test_spoke_passes_hive_slot_ownership_to_the_launch_boundary(rig):
    assert rig.spoke.poll() == "started"
    request = rig.runtime.spawn.call_args.args[0]
    assert request.task["account_slot_hive"] == "hive-a"
    assert request.task["execution_id"] == "execution-a"


@pytest.mark.feature("events-launch-placement")
def test_a_launch_report_carries_the_placed_overlays_and_the_host_overlays_the_hive_declared(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import launch_check

    monkeypatch.setattr(launch_check, "declared", lambda profile, overlays: [profile, *overlays])
    placed = rig.runtime.spawn.return_value.value
    placed.profile, placed.overlays = "engineer", ("frontend",)
    placed.profile_decision = {"validation": {"state": "pending"}}

    assert rig.spoke.poll() == "started"

    [(_, reported)] = [call.args for call in rig.tasks.launched.call_args_list]
    assert (reported.overlays, reported.profile_decision) == (
        ["frontend"],
        {"validation": {"state": "pending"}, launch_check.HOST_OVERLAYS: ["engineer", "frontend"]},
    )
