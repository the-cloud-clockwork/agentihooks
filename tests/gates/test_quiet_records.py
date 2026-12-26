"""The line of a raised quiet flag lives in the swarm's store, so a new controller with an empty home still reads it."""

import io
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.gates import entry, log
from scripts.gates import quiet as gate
from scripts.storage.errors import StoreGone
from scripts.swarm.cli_parser import build_parser
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, ME, OTHER = "demo", "engineer@100001-0001", "engineer@100001-0002"
MIN = 60_000
DAY = 24 * 60 * MIN


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """``roll`` replaces the controller: a new store client on the same store and a home that holds nothing."""
    server = StoreServer()
    now = int(time.time() * 1000)
    found = SimpleNamespace(now=now, pod=0, rows={})

    def roll() -> None:
        found.pod += 1
        found.store = RedisStore(StoreDouble(server))
        found.home = tmp_path / f"pod-{found.pod}"

    def hold(name: str, task: str, started_at: int) -> None:
        found.store.put_agent(SLUG, AgentRecord(name, "eng", task, started_at=started_at))
        found.rows[task] = {"id": task, "state": "claimed", "claimed_by": name}

    def tick(at: int = now) -> list[str]:
        return gate.quiet_pass(found.store, SLUG, found.rows, at, found.home / ".agentihooks" / "swarm")

    monkeypatch.setattr(Path, "home", lambda: found.home)
    found.roll, found.hold, found.tick = roll, hold, tick
    roll()
    found.store.create(SwarmConfig(SLUG, ".", 1, 0))
    hold(ME, "t1", now - 40 * MIN)
    return found


@pytest.mark.feature("quiet-records-outlive-roll")
def test_a_new_controller_reads_the_flag_line_the_old_one_wrote(rig: SimpleNamespace) -> None:
    rig.tick()
    [written] = log.recent(SLUG)
    rig.roll()
    assert log.recent(SLUG) == []
    assert gate.raised(rig.store, SLUG, rig.now - DAY) == [written]
    assert (written["gate"], written["kind"], written["agent"], written["task"], written["at"]) == (
        "quiet",
        "count",
        ME,
        "t1",
        rig.now,
    )


@pytest.mark.feature("quiet-records-outlive-roll")
def test_a_line_is_kept_seven_days_and_no_longer(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.hold(OTHER, "t2", rig.now + 6 * DAY)
    rig.tick(rig.now + 7 * DAY)
    assert [row["agent"] for row in gate.raised(rig.store, SLUG, 0)] == [ME, OTHER]
    assert [row["agent"] for row in gate.raised(rig.store, SLUG, rig.now + 1)] == [OTHER]
    rig.hold("engineer@100001-0003", "t3", rig.now + 6 * DAY)
    rig.tick(rig.now + 7 * DAY + 1)
    assert [row["agent"] for row in gate.raised(rig.store, SLUG, 0)] == [OTHER, "engineer@100001-0003"]
    assert 0 < rig.store.redis.pttl(rig.store.key(SLUG, gate.RAISED)) <= 7 * DAY


@pytest.mark.feature("quiet-records-outlive-roll")
def test_a_store_that_refuses_the_line_costs_only_the_line(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real: Callable[..., Any] = rig.store.redis.pipeline

    def refusing(*given: Any, **named: Any) -> Any:
        pipe = real(*given, **named)
        monkeypatch.setattr(pipe, "zadd", Mock(side_effect=StoreGone("store away")), raising=False)
        return pipe

    monkeypatch.setattr(rig.store.redis, "pipeline", refusing)
    assert rig.tick() == [f"raised the quiet flag on {ME}: 40 minutes with no progress on task t1"]
    assert [row["agent"] for row in log.recent(SLUG)] == [ME]
    assert gate.raised(rig.store, SLUG, 0) == []
    assert "store away" in capsys.readouterr().err


@pytest.mark.feature("quiet-records-outlive-roll")
def test_the_gate_answers_a_call_without_a_write_to_the_store(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.tick()
    monkeypatch.setattr(entry.modes, "swarm_gates", lambda swarm, environ: {})
    away = Mock(side_effect=StoreGone("store away"))
    monkeypatch.setattr(rig.store.redis, "pipeline", away)
    monkeypatch.setattr(rig.store.redis, "zadd", away)
    env = {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": ME, "AGENTIHOOKS_SWARM_TASK": "t1"}
    assert entry.main(["quiet"], io.StringIO(json.dumps({"tool_name": "Read", "tool_input": {}})), env) == 0
    assert [row["kind"] for row in log.recent(SLUG)] == ["count", "observe"]
    away.assert_not_called()
    assert [row["kind"] for row in gate.raised(rig.store, SLUG, 0)] == ["count"]


@pytest.mark.feature("quiet-records-outlive-roll")
def test_the_command_prints_the_lines_of_the_hours_it_is_given(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.tick(rig.now - 5 * MIN)
    rig.hold(OTHER, "t2", rig.now - 90 * MIN)
    rig.tick()
    rig.roll()
    printed: list[list[str]] = []
    for hours in ([], ["--hours", "0.05"]):
        args = build_parser().parse_args([SLUG, "quiet-flags", *hours])
        args.handler(rig.store, args)
        printed.append([row["agent"] for row in json.loads(capsys.readouterr().out)["raised"]])
    assert printed == [[ME, OTHER], [OTHER]]
