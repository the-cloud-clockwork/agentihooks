import re
from collections.abc import Callable
from threading import Barrier, Thread
from types import SimpleNamespace
from typing import Any

import pytest

from tests.hive.test_orders import setup as setup
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import rig as rig
from tests.hive.test_starts import place
from tests.hub import test_admission
from tests.hub.test_admission import LAUNCH, SLUG, ask
from tests.swarm.profile_fixture import validated

pytestmark = pytest.mark.unit
admitting = test_admission.rig


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from scripts.hive import launch_steps

    moved = SimpleNamespace(now=1_000)
    monkeypatch.setattr(launch_steps, "clock", lambda: moved.now)
    return moved


def after(clock: SimpleNamespace, waited: int, answer: Any) -> Callable[..., Any]:
    """A call that takes ``waited`` milliseconds and then returns, or raises, ``answer``."""

    def called(*_: Any) -> Any:
        clock.now += waited
        if isinstance(answer, Exception):
            raise answer
        return answer

    return called


def spawning(clock: SimpleNamespace, outcome: Any) -> Callable[..., Any]:
    """A runtime spawn of 35 ms before its launch command and 4,000 ms in it."""
    from scripts.hive import launch_steps

    def spawn(*_: Any) -> Any:
        clock.now += 30
        launch_steps.mark("profile")
        clock.now += 5
        launch_steps.launched("login")
        clock.now += 4_000
        launch_steps.mark("init-agent")
        return outcome

    return spawn


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().err.splitlines() if line.startswith("hive: launch ")]


@pytest.mark.feature("hive-launch-step-timing")
def test_a_launch_prints_one_line_with_its_steps_and_reports_the_same_total(
    rig: SimpleNamespace, clock: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.tasks.request.side_effect = after(clock, 900, rig.request)
    rig.runtime.spawn.side_effect = spawning(clock, rig.runtime.spawn.return_value)

    assert rig.spoke.poll() == "started"

    assert lines(capsys) == [
        "hive: launch swarm=rig task=task-a agent=agent-a hive=hive-a launched after 935 ms claim=0 reserve=0 "
        "request=900 beat=0 room=0 intent=0 prepare=0 profile=30 login=5 then init-agent=4000 bind=0"
    ]
    [(_, placed)] = [call.args for call in rig.tasks.launched.call_args_list]
    assert placed.launch_timings == {"claim_to_launch_ms": 935}


@pytest.mark.feature("hive-launch-step-timing")
def test_an_ask_the_hub_left_unanswered_counts_from_the_first_claim(
    rig: SimpleNamespace, clock: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import admission

    rig.tasks.request.side_effect = after(clock, 10_000, admission.Unanswered("no answer"))
    assert rig.spoke.poll() == "asked"
    clock.now += 30_000
    rig.tasks.request.side_effect = after(clock, 50, rig.request)
    rig.runtime.spawn.side_effect = spawning(clock, rig.runtime.spawn.return_value)

    assert rig.spoke.poll() == "started"

    [line] = lines(capsys)
    assert "launched after 40085 ms claim=0 reserve=0 unanswered=10000 wait=30000 request=50 " in line


@pytest.mark.feature("hive-launch-step-timing")
def test_a_failed_launch_prints_its_steps_and_reports_no_total(
    rig: SimpleNamespace, clock: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_v2.runtime.base import Outcome, Status

    failed = Outcome("spawn", Status.UNAVAILABLE, "local", None, detail="no seat")
    rig.runtime.spawn.side_effect = spawning(clock, failed)

    assert rig.spoke.poll() == "retry"

    [line] = lines(capsys)
    assert " hive=hive-a failed after 4035 ms claim=0 " in line
    assert line.endswith(" profile=30 login=5 then init-agent=4000 bind=0")
    rig.tasks.launched.assert_not_called()


@pytest.mark.feature("hive-launch-step-timing")
def test_a_launch_that_raises_prints_its_steps_too(
    rig: SimpleNamespace, clock: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.runtime.spawn.side_effect = after(clock, 70, KeyError("profile"))

    assert rig.spoke.poll() == "retry"

    [line] = lines(capsys)
    assert line.endswith(" failed after 70 ms claim=0 reserve=0 request=0 beat=0 room=0 intent=0 prepare=0 bind=70")


@pytest.mark.feature("hive-launch-step-timing")
def test_the_next_launch_of_a_spoke_starts_its_own_times(
    rig: SimpleNamespace, clock: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    rig.runtime.spawn.side_effect = spawning(clock, rig.runtime.spawn.return_value)
    assert rig.spoke.poll() == "started"
    clock.now += 60_000
    second = {**rig.request.task, "id": "task-b", "execution_id": "execution-b"}
    rig.tasks.request.return_value = replace(rig.request, name="agent-b", task=second)
    rig.queue.offer(replace(rig.event, id="ready-b", key="task-b"))
    assert rig.spoke.poll() == "started"

    assert [re.findall(r"task=(\S+) .* launched after (\d+) ms", line) for line in lines(capsys)] == [
        [("task-a", "35")],
        [("task-b", "35")],
    ]


@pytest.mark.feature("hive-launch-step-timing")
def test_launches_side_by_side_never_share_their_steps(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.hive import launch_steps

    together = Barrier(3)

    def launch(name: str) -> None:
        with launch_steps.on(launch_steps.Steps()):
            for step in ("one", "two"):
                together.wait(10)
                launch_steps.mark(f"{name}-{step}")
            launch_steps.launched(f"{name}-login")
            launch_steps.mark("init-agent")
            launch_steps.report("rig", name, f"agent-{name}", "hive-a", True)

    threads = [Thread(target=launch, args=(name,)) for name in ("a", "b", "c")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    found = sorted(lines(capsys))
    assert len(found) == 3
    for name, line in zip(("a", "b", "c"), found, strict=True):
        [(total, steps)] = re.findall(r"launched after (\d+) ms (.*) then ", line)
        assert re.findall(r"(\S+)=\d+", steps) == [f"{name}-one", f"{name}-two", f"{name}-login"]
        assert sum(map(int, re.findall(r"=(\d+)", steps))) == int(total)


@pytest.mark.feature("hive-launch-step-timing")
def test_nothing_is_timed_or_printed_outside_a_hive_launch(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.hive import launch_steps

    launch_steps.mark("profile")
    launch_steps.launched("login")

    assert launch_steps.report("rig", "task-a", "agent-a", "hive-a", True) == {}
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-launch-step-timing")
def test_the_runtime_names_its_steps_and_closes_the_total_at_the_launch_command(
    tmp_path: Any, clock: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import launch_steps
    from scripts.swarm import prompt
    from scripts.swarm.runtime import HerdrRuntime

    built = prompt.build

    def build(*args: Any, **kwargs: Any) -> str:
        clock.now += 70
        return built(*args, **kwargs)

    def run(argv: list[str], **_: Any) -> SimpleNamespace:
        clock.now += 4_000
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    monkeypatch.setattr(prompt, "build", build)
    runtime: Any = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("codex", "open"))
    monkeypatch.setattr(runtime, "conversations", lambda: {})
    monkeypatch.setattr(runtime, "_quota_refresh", after(clock, 300, None))
    config = SimpleNamespace(
        slug="sw", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    steps = launch_steps.Steps()
    with launch_steps.on(steps):
        runtime.spawn(config, "eng", "sw-eng-1", {"id": "t1", "title": "x"})

    assert steps.marks == {
        "quota": 300,
        "profile": 0,
        "harness": 0,
        "prompt": 70,
        "model": 0,
        "account": 0,
        "login": 0,
    }
    assert steps.then == {"init-agent": 4_000}
    assert steps.total == 370


@pytest.mark.feature("hive-launch-step-timing")
def test_the_reported_total_joins_the_launch_timings_already_on_the_record(admitting: SimpleNamespace) -> None:
    store = admitting.store
    admitting.admitter.admit(SLUG, ask())
    [before] = store.agents(SLUG)
    execution = store.execution_occupants(SLUG)[before.seat].execution_id
    store.execution_registry.set_launch(SLUG, execution, {"launch_timings": {"harness_at": 5}})
    launch = {**LAUNCH, "launch_timings": {"claim_to_launch_ms": 935}}

    assert admitting.admitter.launched(SLUG, ask(launch=launch)) is True

    [agent] = store.agents(SLUG)
    assert agent.launch_timings == {"harness_at": 5, "claim_to_launch_ms": 935}


@pytest.mark.feature("hive-launch-step-timing")
def test_a_copy_read_before_the_launch_report_never_empties_the_reported_total(admitting: SimpleNamespace) -> None:
    from dataclasses import replace

    store = admitting.store
    admitting.admitter.admit(SLUG, ask())
    [before] = store.agents(SLUG)
    admitting.admitter.launched(SLUG, ask(launch={**LAUNCH, "launch_timings": {"claim_to_launch_ms": 935}}))

    store.put_agent(SLUG, replace(before, idle_ticks=1))

    [agent] = store.agents(SLUG)
    assert (agent.idle_ticks, agent.launch_timings) == (1, {"claim_to_launch_ms": 935})


@pytest.mark.feature("hive-launch-step-timing")
def test_a_placed_start_carries_the_time_of_its_claim_into_its_own_process(
    setup: SimpleNamespace, clock: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import launch_steps, starts

    begun: dict[str, Any] = {}

    def popen(argv: list[str], **options: Any) -> SimpleNamespace:
        begun.update(options)
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "host")
    monkeypatch.setattr(starts, "_RUNNING", [])
    monkeypatch.setattr(starts.subprocess, "Popen", popen)
    place(setup)
    claimer = starts.Claimer(setup.store, None, "host", "pod-a")
    monkeypatch.setattr(claimer, "_claimed", after(clock, 6_000, True))
    claimer.claim_placed()

    assert begun["env"][launch_steps.CLAIMED_ENV] == "1000"
    assert begun["env"]["AGENTIHOOKS_HIVE_ID"] == "host"


@pytest.mark.feature("hive-launch-step-timing")
def test_a_placed_start_prints_its_steps_and_acknowledges_the_same_total(
    setup: SimpleNamespace, clock: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os

    from scripts.hive import launch_steps, starts
    from scripts.hive.orders import Consumer
    from scripts.swarm import store as swarm_store

    start = place(setup)
    monkeypatch.setenv(launch_steps.CLAIMED_ENV, "1000")
    monkeypatch.setattr(swarm_store, "redis_client", lambda: setup.redis)
    monkeypatch.setattr(setup.redis, "close", lambda: None)
    monkeypatch.setattr(Consumer, "local", lambda redis, hive: setup.consumer)
    setup.runtime.spawn.side_effect = spawning(clock, setup.runtime.spawn.return_value)
    clock.now += 2_000

    starts.run("host", "fixture", "task", start.execution_id, "pod-a")

    [line] = lines(capsys)
    assert line == (
        f"hive: launch swarm=fixture task=task agent={setup.agent.name} hive=host launched after 2035 ms boot=2000 "
        "read=0 config=0 workspace=0 serena=0 mcp=0 order=0 profile=30 login=5 then init-agent=4000 bind=0"
    )
    ack = setup.orders.ack(start)
    assert ack.execution["launch_timings"] == {"harness_at": 1300, "claim_to_launch_ms": 2_035}
    assert launch_steps.CLAIMED_ENV not in os.environ


@pytest.mark.feature("hive-launch-step-timing")
def test_the_fresh_session_check_holds_on_the_installed_code() -> None:
    from scripts.feature_checks import register

    assert register.Register()["hive-launch-steps-named"]() is True


@pytest.mark.feature("hive-launch-step-timing")
def test_the_fresh_session_check_fails_once_the_total_leaves_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_launch_steps
    from scripts.hive import launch_steps

    monkeypatch.setattr(launch_steps, "report", lambda *_: {})

    assert hive_launch_steps.named() is False
