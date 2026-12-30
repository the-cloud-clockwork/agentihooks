"""Steady work and a declared wait keep the quiet flag off, played through the after tool hook, the pass and the wait."""

import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import hook_manager
from scripts.gates import quiet as gate
from scripts.gates.progress import Progress
from scripts.gates.verdicts import Verdicts
from scripts.swarm import idle
from scripts.swarm.store import AgentRecord, RedisStore
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
SLUG, ME = "demo", "ci@100001-0001"
MIN = 60_000
RECORDED = ("18:03:27", "18:05:20", "18:05:38", "18:05:54", "18:06:11")
REPLAY = (
    *("17:34", "17:38", "17:41", "17:46", "17:48", "17:49", "17:50", "17:51", "17:53", "17:54", "17:56", "17:57"),
    *("18:00", *RECORDED, "18:07", "18:08", "18:11", "18:13", "18:16", "18:18"),
)


def clock(text: str) -> int:
    """That time of 26 December 2026, UTC, in epoch milliseconds."""
    hour, minute, *second = map(int, text.split(":"))
    return int(datetime(2026, 12, 26, hour, minute, *second, tzinfo=timezone.utc).timestamp() * 1000)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """A worker whose last progress line is of 17:31, on the machine that also runs the tick."""
    store = RedisStore(StoreDouble())
    found = SimpleNamespace(store=store, now=clock("17:31"), marks=Progress(store.redis, SLUG))
    found.rows = {"t1": {"id": "t1", "state": "claimed", "claimed_by": ME}}
    store.put_agent(SLUG, AgentRecord(ME, "ci", "t1", started_at=clock("17:23")))
    found.marks.outcome(ME, gate.STATUS, found.now)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(time, "time", lambda: found.now / 1000)
    monkeypatch.setattr("scripts.swarm.hook_redis.client", lambda environ=None: store.redis)
    for name, value in (("SWARM", SLUG), ("AGENT_NAME", ME), ("SWARM_TASK", "t1")):
        monkeypatch.setenv(f"AGENTIHOOKS_{name}", value)

    def tick(at: int) -> list[str]:
        found.now = at
        return gate.quiet_pass(store, SLUG, found.rows, at)

    def call(at: int, answer: Any, **given: str) -> None:
        found.now = at
        hook_manager._swarm_outcome({"tool_name": "Bash", "tool_input": given, "tool_response": answer})

    found.tick, found.call = tick, call
    found.flag = Verdicts(SLUG, gate.NAME).path(ME)
    return found


def every(rig: SimpleNamespace, minutes: int, answers: Any, command: str = "python measure.py {n}") -> list[str]:
    """What the pass does from 17:31 to 18:31 beside one call every that many minutes."""
    done: list[str] = []
    for n in range(1, 60 // minutes + 1):
        at = clock("17:31") + n * minutes * MIN
        done += rig.tick(at)
        rig.call(at, answers(n), command=command.format(n=n), description=f"Look for the time number {n}")
    return done


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_the_replayed_agent_that_never_paused_is_not_flagged_at_any_of_its_five_recorded_calls(
    rig: SimpleNamespace,
) -> None:
    for number, text in enumerate(REPLAY):
        assert rig.tick(clock(text)) == [], text
        assert not rig.flag.exists(), text
        rig.call(clock(text), {"stdout": f"rows of measurement {number}"}, command=f"python quick.py step-{number}")
    assert rig.tick(clock("18:20")) == []
    assert gate.raised(rig.store, SLUG, 0) == []


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_an_agent_that_stops_after_steady_work_is_flagged_thirty_minutes_after_its_last_new_result(
    rig: SimpleNamespace,
) -> None:
    for text in ("17:40", "17:45", "17:50"):
        rig.call(clock(text), {"stdout": text}, command=f"python quick.py {text}")
    assert rig.tick(clock("18:19")) == []
    assert rig.tick(clock("18:20")) == [f"raised the quiet flag on {ME}: 30 minutes with no progress on task t1"]


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_an_agent_with_no_call_for_thirty_minutes_and_no_wait_is_flagged(rig: SimpleNamespace) -> None:
    assert rig.tick(clock("18:00")) == []
    assert rig.tick(clock("18:01")) == [f"raised the quiet flag on {ME}: 30 minutes with no progress on task t1"]
    assert rig.flag.exists()


@pytest.mark.parametrize(
    "answer",
    [
        {"stdout": "run 52 still going, {n} minutes 7s"},
        "Chunk ID: 4f{n}a\nWall time: {n}.2 seconds\nOutput:\nstill going",
    ],
)
@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_a_poll_that_brings_the_same_answer_is_no_work(rig: SimpleNamespace, answer: Any) -> None:
    def told(n: int) -> Any:
        return answer.replace("{n}", str(n)) if isinstance(answer, str) else {"stdout": answer["stdout"].format(n=n)}

    assert len(every(rig, 3, told, "gh run view 52")) == 1


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_talk_to_the_swarm_is_no_work(rig: SimpleNamespace) -> None:
    said = every(rig, 3, lambda n: {"stdout": f"sent {'x' * n}"}, f"agentihooks swarm {SLUG} say 'still {{n}}'")
    assert len(said) == 1


@pytest.mark.parametrize(("minutes", "flags"), [(10, 0), (12, 1)])
@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_only_results_at_most_ten_minutes_apart_are_steady_work(rig: SimpleNamespace, minutes: int, flags: int) -> None:
    assert len(every(rig, minutes, lambda n: {"stdout": "x" * n})) == flags


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_a_call_with_no_result_is_no_work(rig: SimpleNamespace) -> None:
    assert len(every(rig, 3, lambda n: None)) == 1


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_steady_work_leaves_the_minutes_the_health_findings_read(rig: SimpleNamespace) -> None:
    every(rig, 3, lambda n: {"stdout": "x" * n})
    agents = rig.store.agents(SLUG)
    assert gate.quiet_minutes(rig.store.redis, SLUG, agents, rig.rows, clock("18:31")) == {ME: 60}


@pytest.mark.parametrize("on", [None, {"kind": "checks", "target": "https://github.com/o/r/pull/7"}])
@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_a_declared_wait_lifts_the_standing_flag_with_no_pass_and_no_beat(
    rig: SimpleNamespace, on: dict[str, str] | None
) -> None:
    rig.tick(clock("18:03"))
    assert rig.flag.exists()
    reason = "" if on else "two measurements"
    idle.declare_wait(rig.store.redis, SLUG, ME, clock("18:11"), reason, clock("18:06"), on=on)
    assert (rig.marks.read(ME).quiet, rig.flag.exists()) == ("", False)
    assert rig.tick(clock("18:07")) == []


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_a_wait_that_names_nothing_leaves_the_flag(rig: SimpleNamespace) -> None:
    rig.tick(clock("18:03"))
    idle.declare_wait(rig.store.redis, SLUG, ME, clock("18:11"), " ", clock("18:06"))
    assert rig.marks.read(ME).quiet
    assert rig.flag.exists()


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_a_wait_declared_while_the_pass_runs_is_not_flagged(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = gate.quiet_minutes

    def then_waits(*given: Any) -> dict[str, int]:
        found = real(*given)
        idle.declare_wait(rig.store.redis, SLUG, ME, clock("18:11"), "a build", clock("18:03"))
        return found

    monkeypatch.setattr(gate, "quiet_minutes", then_waits)
    assert rig.tick(clock("18:03")) == []
    assert not rig.flag.exists()
