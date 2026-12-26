"""The quiet flag from the tick in the controller's home to the gate in the home of a hive, over one shared store."""

import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.gates import entry, log
from scripts.gates import quiet as gate
from scripts.hive.orders import Consumer
from scripts.storage.errors import StoreGone
from scripts.swarm import commands, idle
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_workspace
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, ME, READER, HIVE, CONTROLLER = "demo", "engineer@100001-0001", "reviewer@100001-0002", "hive-a", "controller"
MIN = 60_000
RAISED = f"raised the quiet flag on {ME}: 40 minutes with no progress on task t1"
LEDGER = {"tasks": [{"id": "t1", "workspace": "~/.agentihooks/swarm/demo/tasks/t1"}]}


class FakeLedger:
    def comment(self, slug: str, task_id: str, text: str, by: str) -> None:
        """Take the line of a progress report."""


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """``at`` moves this process to the controller or the hive, each with its own home and store client."""
    server = StoreServer()
    stores: dict[str, Any] = {name: RedisStore(StoreDouble(server)) for name in (CONTROLLER, HIVE)}
    stores[CONTROLLER].create(SwarmConfig(SLUG, ".", 1, 0))
    began = int(time.time() * 1000)
    agent = AgentRecord(ME, "eng", "t1", execution_id="run-1", hive=HIVE, started_at=began - 40 * MIN)
    found = SimpleNamespace(acting=CONTROLLER, stores=stores, listed=[agent], now=began)
    monkeypatch.setattr(RedisStore, "agents", lambda self, slug: found.listed)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / found.acting)
    monkeypatch.setattr(commands, "hive_id", lambda: found.acting)
    found.gates = {"quiet": "enforce"}
    monkeypatch.setattr(entry.modes, "swarm_gates", lambda swarm, environ: found.gates)
    rows = found.rows = {"t1": {"id": "t1", "state": "claimed", "claimed_by": ME}}

    def tick(now: int = began) -> list[str]:
        found.acting = CONTROLLER
        ledger_workspace.mirror(stores[CONTROLLER], SLUG, LEDGER)
        return gate.quiet_pass(stores[CONTROLLER], SLUG, rows, now)

    def beat() -> None:
        found.acting = HIVE
        Consumer(stores[HIVE].redis, HIVE, Mock()).sync_workspaces(45)

    def call(tool: str = "Read", name: str = ME, **given: str) -> int:
        found.acting = HIVE
        env = {**os.environ, "AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM_TASK": "t1"}
        return entry.main(["quiet"], io.StringIO(json.dumps({"tool_name": tool, "tool_input": given})), env)

    def wrote(at: int) -> None:
        found.acting = HIVE
        path = ledger_workspace.folder(SLUG, "t1") / "progress.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("tests written\n")
        os.utime(path, (at / 1000, at / 1000))

    found.tick, found.beat, found.call, found.wrote = tick, beat, call, wrote
    return found


def flag_file(rig: SimpleNamespace, name: str = ME) -> Path:
    """The file the bash shim tests on the hive."""
    rig.acting = HIVE
    return Path.home() / ".agentihooks" / "swarm" / SLUG / "gates" / "quiet" / name


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_flag_the_controller_raised_refuses_the_agent_on_its_hive_until_it_reports(rig: SimpleNamespace) -> None:
    assert rig.tick() == [RAISED]
    rig.beat()
    assert flag_file(rig).exists()
    assert rig.call() == 2
    assert rig.call("Bash", command=f"agentihooks swarm {SLUG} progress --doing tests --ends-when green") == 0
    gate.report(rig.stores[HIVE], FakeLedger(), SLUG, rig.listed[0], gate.Status("tests", "green"), rig.now)
    assert not flag_file(rig).exists()
    rig.beat()
    assert not flag_file(rig).exists()
    assert rig.call() == 0
    assert rig.tick(rig.now + MIN) == []


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_the_shipped_gate_records_the_call_it_would_refuse_and_lets_it_through(rig: SimpleNamespace) -> None:
    rig.gates = {}
    rig.tick()
    rig.beat()
    assert rig.call() == 0
    [row] = log.recent(SLUG)
    assert (row["gate"], row["kind"], row["agent"], row["tool"]) == ("quiet", "observe", ME, "Read")
    assert row["reason"].startswith("quiet for 40 minutes on task t1")


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_rewritten_copy_of_the_progress_file_never_hides_a_quiet_agent(rig: SimpleNamespace) -> None:
    rig.wrote(rig.now - 35 * MIN)
    rig.beat()
    assert rig.tick() == [RAISED.replace("40", "35")]


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_progress_line_on_the_hive_counts_and_clears_the_flag(rig: SimpleNamespace) -> None:
    rig.tick()
    rig.beat()
    rig.wrote(rig.now)
    rig.beat()
    assert rig.tick(rig.now + MIN) == [f"cleared the quiet flag on {ME}"]
    rig.beat()
    assert not flag_file(rig).exists()


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_copy_no_beat_renews_refuses_nothing(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.tick()
    rig.beat()
    real = time.time
    monkeypatch.setattr(gate.time, "time", lambda: real() + 170)
    assert rig.call() == 2
    monkeypatch.setattr(gate.time, "time", lambda: real() + 190)
    assert rig.call() == 0


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_declared_wait_is_never_flagged_on_a_hive(rig: SimpleNamespace) -> None:
    on = {"kind": "task", "target": "t2"}
    rig.acting = HIVE
    idle.declare_wait(rig.stores[HIVE].redis, SLUG, ME, rig.now + 60 * MIN, "t2 first", rig.now, on=on)
    assert rig.tick() == []
    rig.beat()
    assert rig.call() == 0


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_later_reviewer_of_the_task_never_takes_the_flag_from_its_holder(rig: SimpleNamespace) -> None:
    rig.listed.append(AgentRecord(READER, "review", "t1", execution_id="run-2", hive=HIVE, started_at=rig.now))
    rig.tick()
    rig.beat()
    assert flag_file(rig).exists()
    assert not flag_file(rig, READER).exists()


@pytest.mark.feature("quiet-flag-reaches-hives")
@pytest.mark.parametrize("change", [{"hive": "hive-b"}, {"state": "finished"}])
def test_a_hive_takes_only_the_flags_of_the_live_agents_it_runs(rig: SimpleNamespace, change: dict[str, str]) -> None:
    rig.tick()
    rig.listed[:] = [AgentRecord(**{**rig.listed[0].__dict__, **change})]
    rig.beat()
    assert not flag_file(rig).exists()


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_a_beat_leaves_the_copy_of_an_agent_another_writer_of_the_home_runs(rig: SimpleNamespace) -> None:
    rig.listed[:] = [AgentRecord(ME, "eng", "t1", started_at=rig.now - 40 * MIN)]
    gate.quiet_pass(rig.stores[CONTROLLER], SLUG, rig.rows, rig.now, flag_file(rig).parents[3])
    rig.beat()
    assert flag_file(rig).exists()


@pytest.mark.feature("quiet-flag-reaches-hives")
@pytest.mark.parametrize("error", [OSError("disk full"), StoreGone("store away")])
def test_a_flag_that_cannot_be_read_or_written_never_ends_the_beat(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    monkeypatch.setattr(gate, "deliver", Mock(side_effect=error))
    rig.beat()
    assert str(error) in capsys.readouterr().err
