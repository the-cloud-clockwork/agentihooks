"""The verdict of a task's plan over two machines, each with its own home, and the one store both reach."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import entry, intent, log
from scripts.gates.verdicts import Verdicts
from scripts.storage.errors import NotPermitted, StoreSilent
from scripts.swarm import hook_redis
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, ME, TASK, OTHER = "demo", "engineer@100001-0001", "t1", "t2"
WORKSTATION, HIVE = "workstation", "hive"
NOW = 1_000_000_000
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
PIECE = {"what": "Close it", "areas": ["close.py"], "why": "finished work closes", "kept": True}
DOC: dict[str, Any] = {"overview": "Swarm tooling.", "phases": []}
TRACED: dict[str, Any] = {"plan_hash": "h1", "pieces": [PIECE]}
SCOPE = {"id": "c1", "by": "master@a1b2c3-0001", "at": NOW + 5, "text": "In scope: Close it"}
COVERED = {"id": "c2", "by": "master@a1b2c3-0001", "at": NOW + 5, "text": "Covered: the roll is what it asks"}
REFUSED, PASSED = {"verdict": "fail", "reason": "off the phase"}, {"verdict": "pass", "reason": "serves the phase"}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """``acting`` moves this process to one machine; the classifier refuses a plan until a ruling stands on its task."""
    server = StoreServer()
    found = SimpleNamespace(
        acting=WORKSTATION, opened=0, judged=0, down=None, unruled=REFUSED, client=StoreDouble(server)
    )

    def client(environ: Any = None) -> Any:
        found.opened += 1
        if found.down is not None:
            raise found.down
        return found.client

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        found.judged += 1
        return PASSED if state.get("scope_rulings") or state.get("coverage_ruling") else found.unruled

    monkeypatch.setattr(Path, "home", lambda: tmp_path / found.acting)
    monkeypatch.setattr(hook_redis, "client", client)
    monkeypatch.setattr(intent, "judged", judged)
    monkeypatch.setattr(entry.modes, "swarm_gates", lambda swarm, environ: {"intent": "enforce"})

    def trace(where: str, *comments: dict[str, Any], at: int = NOW, task: str = TASK, **fields: Any) -> str | None:
        found.acting = where
        row = {"id": task, "title": task, "description": "Close it.", "claimed_by": ME, "comments": [*comments]}
        checked = intent.plan_check(SLUG, {**DOC, "tasks": [{**row, **fields}]}, task, TRACED, "enforce", at)
        return checked["verdict"] if checked else None

    def done(where: str, task: str = TASK) -> bool:
        found.acting = where
        env = {**os.environ, "AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": ME, "AGENTIHOOKS_SWARM_TASK": task}
        command = f"agentihooks swarm {SLUG} done --commit {COMMIT}"
        given = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return entry.main(["intent"], io.StringIO(given), env) == 0

    found.trace, found.done = trace, done
    return found


def refused_before_the_store(rig: SimpleNamespace, **fields: Any) -> None:
    """A refusal the workstation stored while no store kept the verdicts of plans."""
    held = rig.down
    rig.down = StoreSilent("no answer")
    rig.unruled = {**REFUSED, **fields}
    assert rig.trace(WORKSTATION) == "fail"
    rig.down = held


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_ruling_judged_on_one_machine_closes_the_task_on_the_other(rig: SimpleNamespace) -> None:
    assert [rig.trace(WORKSTATION), rig.trace(HIVE)] == ["fail", "fail"]
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [False, False]
    assert rig.trace(HIVE, SCOPE, at=NOW + 10) == "pass"
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [True, True]
    rig.down = StoreSilent("no answer")
    assert rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_refusal_with_no_ruling_holds_on_every_machine_and_is_judged_once(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION) == "fail"
    rig.unruled = PASSED
    assert rig.trace(HIVE, at=NOW + 10) == "fail"
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [False, False]
    assert rig.judged == 1


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_pass_another_machine_gave_with_no_ruling_clears_no_refusal(rig: SimpleNamespace) -> None:
    refused_before_the_store(rig)
    rig.unruled = PASSED
    assert rig.trace(HIVE, at=NOW + 10) == "pass"
    assert not rig.done(WORKSTATION)
    assert rig.trace(WORKSTATION, at=NOW + 20) == "fail"


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_ruling_clears_only_the_task_it_stands_on(rig: SimpleNamespace) -> None:
    assert [rig.trace(WORKSTATION), rig.trace(WORKSTATION, task=OTHER)] == ["fail", "fail"]
    assert rig.trace(HIVE, SCOPE, at=NOW + 10, task=OTHER) == "pass"
    assert [rig.done(WORKSTATION), rig.done(WORKSTATION, OTHER)] == [False, True]


@pytest.mark.feature("intent-ruling-every-machine")
@pytest.mark.parametrize("fault", [{"weakened": True}, {"missing_work": True}])
@pytest.mark.parametrize(("comment", "clears"), [(SCOPE, False), (COVERED, True)])
def test_a_fault_only_a_coverage_ruling_clears_outlives_a_scope_ruling(
    rig: SimpleNamespace, fault: dict[str, Any], comment: dict[str, Any], clears: bool
) -> None:
    refused_before_the_store(rig, **fault)
    rig.unruled = REFUSED
    assert rig.trace(HIVE, at=NOW + 1) == "fail"
    assert rig.trace(HIVE, comment, at=NOW + 10) == "pass"
    assert rig.done(WORKSTATION) is clears


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_revised_plan_that_passed_elsewhere_replaces_the_refusal(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION) == "fail"
    rig.unruled = PASSED
    assert rig.trace(HIVE, at=NOW + 10, description="Close it on every machine.") == "pass"
    assert rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_an_older_shared_verdict_never_replaces_a_newer_refusal(rig: SimpleNamespace) -> None:
    assert rig.trace(HIVE, SCOPE, at=NOW - 10) == "pass"
    rig.acting = WORKSTATION
    Verdicts(SLUG, "intent").write(TASK, "fail", "off the phase", NOW, planned="h2")
    assert not rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_ruling_counts_when_the_clock_of_the_machine_that_judged_it_runs_behind(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION) == "fail"
    assert rig.trace(HIVE, SCOPE, at=NOW - 600_000) == "pass"
    assert rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_ruling_without_a_time_counts_on_the_other_machine(rig: SimpleNamespace) -> None:
    untimed = {key: value for key, value in SCOPE.items() if key != "at"}
    assert rig.trace(WORKSTATION) == "fail"
    assert rig.trace(HIVE, untimed, at=NOW + 10) == "pass"
    assert rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_pass_of_this_machine_outlives_a_refusal_of_the_same_plan_elsewhere(rig: SimpleNamespace) -> None:
    rig.unruled = PASSED
    held, rig.down = rig.down, StoreSilent("no answer")
    assert rig.trace(WORKSTATION) == "pass"
    rig.down, rig.unruled = held, REFUSED
    assert rig.trace(HIVE, at=NOW + 10) == "fail"
    assert rig.trace(WORKSTATION, SCOPE, at=NOW + 20) == "pass"
    assert rig.judged == 2
    assert rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_shared_verdict_nobody_can_read_leaves_the_refusal(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION) == "fail"
    [key] = rig.client.scan_iter(match="*plan-verdict*")
    rig.client.set(key, "{broken")
    assert not rig.done(WORKSTATION)


@pytest.mark.feature("intent-ruling-every-machine")
@pytest.mark.parametrize("down", [StoreSilent("no answer"), NotPermitted("not this key")])
def test_a_store_that_fails_changes_no_answer_and_is_counted(rig: SimpleNamespace, down: Exception) -> None:
    rig.down = down
    assert rig.trace(WORKSTATION) == "fail"
    assert not rig.done(WORKSTATION)
    assert rig.trace(WORKSTATION, SCOPE, at=NOW + 10) == "pass"
    assert rig.done(WORKSTATION)
    counted = [row for row in log.recent(SLUG) if row["kind"] == "count"]
    assert [row["task"] for row in counted] == [TASK, TASK]
    assert all(str(down) in row["reason"] for row in counted)


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_write_the_store_refuses_keeps_the_verdict_on_its_machine(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*given: Any, **named: Any) -> None:
        raise NotPermitted("not this key")

    monkeypatch.setattr(rig.client, "set", refuse)
    assert rig.trace(HIVE) == "fail"
    assert not rig.done(HIVE)
    [row] = [row for row in log.recent(SLUG) if row["kind"] == "count"]
    assert "not this key" in row["reason"]


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_plan_is_judged_again_on_a_ruling_once_the_task_holds_a_commit_link(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION) == "fail"
    assert rig.trace(WORKSTATION, SCOPE, at=NOW + 10, pr_url=COMMIT) == "pass"
    assert rig.done(WORKSTATION)
    assert rig.trace(WORKSTATION, SCOPE, at=NOW + 20, pr_url="https://github.com/o/r/pull/9") is None


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_call_the_machines_own_verdict_lets_through_opens_no_store(rig: SimpleNamespace) -> None:
    assert rig.trace(WORKSTATION, SCOPE) == "pass"
    before = rig.opened
    assert rig.done(WORKSTATION)
    assert rig.opened == before


@pytest.mark.feature("intent-ruling-every-machine")
def test_an_unanswered_check_is_shared_and_its_verdict_lapses(rig: SimpleNamespace) -> None:
    rig.unruled = {"verdict": "unchecked", "reason": "no answer"}
    assert rig.trace(HIVE) == "unchecked"
    [key] = rig.client.scan_iter(match="*plan-verdict*")
    assert json.loads(rig.client.get(key))["verdict"] == "unchecked"
    assert key.endswith(f"swarm:{SLUG}:plan-verdict:{TASK}")
    assert 0 < rig.client.ttl(key) <= 30 * 24 * 3600
    assert rig.trace(HIVE, SCOPE, at=NOW + 10) == "pass"
    assert json.loads(rig.client.get(key))["verdict"] == "pass"


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_caller_that_names_its_home_keeps_to_it(rig: SimpleNamespace, tmp_path: Path) -> None:
    doc = {**DOC, "tasks": [{"id": TASK, "title": "t1", "description": "Close it.", "comments": []}]}
    assert intent.plan_check(SLUG, doc, TASK, TRACED, "enforce", NOW, home=tmp_path / "own") == REFUSED
    assert rig.opened == 0


@pytest.mark.feature("intent-ruling-every-machine")
@pytest.mark.parametrize("ruling", [SCOPE, COVERED])
def test_an_unanswered_rejudge_replaces_the_refusal_on_every_machine(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ruling: dict[str, Any]
) -> None:
    assert [rig.trace(WORKSTATION), rig.trace(HIVE)] == ["fail", "fail"]
    monkeypatch.setattr(intent, "judged", lambda state: {"verdict": "unchecked", "reason": "no answer"})
    assert rig.trace(HIVE, ruling, at=NOW + 10) == "unchecked"
    [key] = rig.client.scan_iter(match="*plan-verdict*")
    assert json.loads(rig.client.get(key))["verdict"] == "unchecked"
    for where in (HIVE, WORKSTATION):
        assert rig.done(where)
        record = Verdicts(SLUG, "intent").read(TASK)
        assert record is not None and record["verdict"] == "unchecked"
        assert rig.trace(where, ruling, at=NOW + 20) == "unchecked"


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_fresh_answered_refusal_on_the_ruling_still_reaches_every_machine(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert [rig.trace(WORKSTATION), rig.trace(HIVE)] == ["fail", "fail"]
    monkeypatch.setattr(intent, "judged", lambda state: {**REFUSED, "reason": "fresh refusal"})
    assert rig.trace(HIVE, SCOPE, at=NOW + 10) == "fail"
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [False, False]
    for where in (WORKSTATION, HIVE):
        rig.acting = where
        record = Verdicts(SLUG, "intent").read(TASK)
        assert record is not None and record["reason"] == "fresh refusal"


@pytest.mark.feature("intent-ruling-every-machine")
def test_a_fresh_refusal_replaces_unchecked_on_every_machine(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert [rig.trace(WORKSTATION), rig.trace(HIVE)] == ["fail", "fail"]
    monkeypatch.setattr(intent, "judged", lambda state: {"verdict": "unchecked", "reason": "no answer"})
    assert rig.trace(HIVE, SCOPE, at=NOW + 10) == "unchecked"
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [True, True]
    monkeypatch.setattr(intent, "judged", lambda state: {**REFUSED, "reason": "fresh refusal"})
    amended = {**SCOPE, "at": NOW + 30}
    assert rig.trace(HIVE, amended, at=NOW + 40) == "fail"
    assert [rig.done(WORKSTATION), rig.done(HIVE)] == [False, False]
