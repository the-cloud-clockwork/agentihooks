import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.targets.normalizer import normalize_payload
from scripts.feature_checks import reader_records, refused_launch_budget
from scripts.gates import Call, Gate, Who, denied, entry, modes
from scripts.gates.budget import Budget
from scripts.gates.log import swarm_home
from scripts.gates.recon import HEADINGS, RECON
from scripts.gates.subagents import SubagentBudget, refusal, review_refusal
from scripts.gates.verdicts import Verdicts
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_workspace
from tests.swarm.client_class import client_class
from tests.swarm.review_ledger import ReviewLedger

ME = Who(name="engineer@1-1", swarm="demo", lane="eng", task="t1")


def state(tmp_path):
    return Verdicts("demo", "subagents", tmp_path)


def rows(tmp_path):
    path = tmp_path / "demo" / "gates" / "log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def launch(kind="general-purpose", tool="Agent"):
    return Call(tool, {"subagent_type": kind, "description": "read", "prompt": "go"})


def test_it_is_a_gate_that_enforces_by_default():
    gate = SubagentBudget()
    assert isinstance(gate, Gate)
    assert (gate.name, gate.default_mode, gate.launches, gate.continuations) == ("subagents", "enforce", 8, 8)


def test_a_swarm_config_naming_no_mode_denies_the_launch_past_the_cap(tmp_path, monkeypatch):
    monkeypatch.setitem(entry.GATES, "subagents", SubagentBudget(launches=1, continuations=1))
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    payload = json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "go"}, "session_id": "sid-1"})
    codes = [entry.main(["subagents"], io.StringIO(payload), environ, tmp_path) for _ in range(2)]
    assert codes == [0, 2]
    assert [r["kind"] for r in rows(tmp_path)] == ["count", "deny"]


def test_it_matches_launch_and_continuation_tools_only():
    gate = SubagentBudget()
    assert [gate.matches(Call(tool)) for tool in ("Agent", "Task", "SendMessage", "Bash", "Read", "")] == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]


def test_a_third_launch_is_refused_whatever_the_sub_agents_name(tmp_path):
    gate = SubagentBudget(launches=2, continuations=2)
    calls = [launch("standards-reader"), launch("Explore", tool="Task"), launch("anything-else")]
    decisions = [gate.decide(call, ME, state(tmp_path)) for call in calls]
    assert [d.allowed for d in decisions] == [True, True, False]
    assert decisions[2].reason == refusal("demo", "t1", "launches", 2)


def test_a_third_continuation_is_refused_and_launches_keep_their_own_count(tmp_path):
    gate = SubagentBudget(launches=2, continuations=2)
    decide = lambda tool: gate.decide(Call(tool, {"to": "reader"}), ME, state(tmp_path)).allowed  # noqa: E731
    assert [decide("SendMessage") for _ in range(3)] == [True, True, False]
    assert decide("Agent") is True


@pytest.mark.feature("subagent-limits-from-environment")
def test_the_launch_continuation_and_review_limits_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    from scripts.gates import subagents

    assert vars(subagents.from_environ({})) == {"launches": 8, "continuations": 8, "readers": 2}
    environ = {
        "AGENTIHOOKS_SUBAGENT_LAUNCHES": "3",
        "AGENTIHOOKS_SUBAGENT_CONTINUATIONS": "4",
        "AGENTIHOOKS_REVIEW_READERS": "1",
    }
    assert vars(subagents.from_environ(environ)) == {"launches": 3, "continuations": 4, "readers": 1}
    assert vars(subagents.from_environ({"AGENTIHOOKS_REVIEW_READERS": "many"}))["readers"] == 2
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.find_spec("scripts.gates.entry")
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    assert vars(fresh.GATES["subagents"]) == {"launches": 3, "continuations": 4, "readers": 1}


@pytest.mark.feature("subagent-limits-from-environment")
def test_a_third_reader_or_critic_launch_is_refused_by_default(tmp_path: Path) -> None:
    gate = SubagentBudget()
    calls = [launch("standards-reader"), launch("design-critic"), launch("code-critic"), launch("general-purpose")]
    decisions = [gate.decide(call, ME, state(tmp_path)) for call in calls]
    assert [d.allowed for d in decisions] == [True, True, False, True]
    assert decisions[2].reason.startswith("the review limit for task t1 is spent: 2 of 2 reader or critic launches")


@pytest.mark.feature("subagent-limits-from-environment")
def test_a_still_owed_reader_passes_a_spent_review_limit_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget()
    calls = [
        launch("design-critic"),
        launch("code-critic"),
        launch("standards-reader"),
        launch("spec-reader"),
        launch("standards-reader"),
        launch("third-critic"),
    ]
    decisions = [gate.decide(call, ME, state(tmp_path)) for call in calls]
    assert [d.allowed for d in decisions] == [True, True, True, True, False, False]
    assert {d.reason for d in decisions if not d.allowed} == {review_refusal("demo", "t1", 2)}


def test_each_allowed_call_writes_a_count_row_and_a_refused_one_does_not(tmp_path):
    gate = SubagentBudget(launches=1, continuations=1)
    gate.decide(launch(), ME, state(tmp_path))
    gate.decide(Call("SendMessage"), ME, state(tmp_path))
    gate.decide(launch(), ME, state(tmp_path))
    assert [(r["gate"], r["kind"], r["agent"], r["task"], r["tool"], r["reason"]) for r in rows(tmp_path)] == [
        ("subagents", "count", ME.name, "t1", "Agent", "sub-agent launches 1 of 1 for task t1"),
        ("subagents", "count", ME.name, "t1", "SendMessage", "sub-agent continuations 1 of 1 for task t1"),
    ]
    budget = Budget("demo", "subagents", tmp_path)
    assert (budget.spent("t1", "launches"), budget.spent("t1", "continuations")) == (1, 1)


def test_each_task_has_its_own_budget(tmp_path):
    gate = SubagentBudget(launches=1, continuations=1)
    other = Who(name="engineer@1-2", swarm="demo", lane="eng", task="t2")
    assert gate.decide(launch(), ME, state(tmp_path)).allowed
    assert gate.decide(launch(), other, state(tmp_path)).allowed
    assert not gate.decide(launch(), ME, state(tmp_path)).allowed


def test_a_review_reader_launched_twice_is_recorded_once(tmp_path):
    gate = SubagentBudget()
    for _ in range(2):
        gate.decide(Call("Agent", {"name": "spec-reader", "prompt": "go"}), ME, state(tmp_path))
    assert Budget("demo", "subagents", tmp_path).spent("t1", "spec-reader") == 1


def test_a_session_outside_a_swarm_task_is_never_counted(tmp_path):
    gate = SubagentBudget(launches=0, continuations=0)
    for who in (Who(), Who(name="master@1-1", swarm="demo", lane="master"), Who(swarm="demo", task="t1")):
        assert gate.decide(launch(), who, state(tmp_path)).allowed
    assert rows(tmp_path) == []


def write_recon() -> None:
    folder = ledger_workspace.folder("demo", "t1")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / RECON).write_text("".join(f"{heading}\nx\n" for heading in HEADINGS))


@pytest.mark.feature("subagent-recon-scouters")
def test_recon_scouters_before_a_valid_recon_plan_leave_the_review_readers_their_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(
        "scripts.gates.subagents.record_on_ledger", lambda who, readers, *args: recorded.extend(readers)
    )
    gate = SubagentBudget()
    assert all(gate.decide(launch("scouter"), ME, state(tmp_path)).allowed for _ in range(9))
    assert Budget("demo", "subagents", tmp_path).spent("t1", "launches") == 1
    assert [(r["gate"], r["kind"], r["tool"], r["reason"]) for r in rows(tmp_path)] == [
        (
            "subagents",
            "count",
            "Agent",
            f"recon scouter {n} of 8 for task t1, not counted before its recon plan is valid",
        )
        for n in range(1, 9)
    ] + [("subagents", "count", "Agent", "sub-agent launches 1 of 8 for task t1")]
    write_recon()
    readers = [gate.decide(launch(reader), ME, state(tmp_path)) for reader in ("standards-reader", "spec-reader")]
    assert [d.allowed for d in readers] == [True, True]
    assert recorded == ["standards-reader", "spec-reader"]
    assert gate.decide(launch("scouter"), ME, state(tmp_path)).allowed
    assert rows(tmp_path)[-1]["reason"] == "sub-agent launches 4 of 8 for task t1"


@pytest.mark.feature("subagent-recon-scouters")
def test_only_scouter_launches_before_a_valid_recon_plan_go_uncounted(tmp_path: Path) -> None:
    gate = SubagentBudget(launches=1, continuations=1)
    assert gate.decide(launch("Explore"), ME, state(tmp_path)).allowed
    assert not gate.decide(launch("general-purpose"), ME, state(tmp_path)).allowed
    assert gate.decide(launch("scouter"), ME, state(tmp_path)).allowed
    assert gate.decide(launch("scouter", tool="Task"), ME, state(tmp_path)).allowed
    assert gate.decide(Call("SendMessage", {"subagent_type": "scouter"}), ME, state(tmp_path)).allowed
    assert gate.decide(Call("SendMessage", {"subagent_type": "scouter"}), ME, state(tmp_path)).allowed
    write_recon()
    assert not gate.decide(launch("scouter"), ME, state(tmp_path)).allowed


def test_the_refusal_names_the_spend_the_cap_and_the_way_out():
    assert refusal("demo", "t1", "launches", 8) == (
        "the sub-agent budget for task t1 is spent: 8 of 8 launches. Go on without more sub-agents, file "
        'each open finding as a follow-up, or block with agentihooks swarm demo block "<why>"'
    )


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_continuation_refusal_names_each_owed_readers_fresh_launch(tmp_path: Path) -> None:
    gate = SubagentBudget(continuations=1)
    call = Call("SendMessage", {"to": "reader"})
    assert gate.decide(call, ME, state(tmp_path)).allowed
    decision = gate.decide(call, ME, state(tmp_path))
    assert not decision.allowed
    assert decision.reason == (
        "the sub-agent budget for task t1 is spent: 1 of 1 continuations. "
        "One review reader, named standards-reader or spec-reader, may still launch if it has not run. "
        "Go on without more sub-agents, file each open finding as a follow-up, "
        'or block with agentihooks swarm demo block "<why>"'
    )


class Unreachable:
    def task(self, slug: str, task_id: str) -> dict:
        raise OSError("connection refused")


class Refusing(ReviewLedger):
    def update_task(self, *args: object, **kwargs: object) -> dict:
        raise SwarmError("ledger demo: server refused: task_update may set only")


@pytest.mark.feature("review-state-on-ledger")
def test_a_reader_launch_is_recorded_on_the_ledger_task_beside_its_local_counter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget()
    gate.decide(Call("Agent", {"name": "standards-reader", "prompt": "go"}), ME, state(tmp_path))
    gate.decide(Call("Task", {"subagent_type": "spec-reader"}), ME, state(tmp_path))
    gate.decide(launch(), ME, state(tmp_path))
    assert ledger.rows["t1"]["review_readers"] == ["spec-reader", "standards-reader"]
    assert [(write["by"], write["if_match"]) for write in ledger.writes] == [
        (ME.name, {"review_readers": []}),
        (ME.name, {"review_readers": ["standards-reader"]}),
    ]
    budget = Budget("demo", "subagents", tmp_path)
    assert (budget.spent("t1", "standards-reader"), budget.spent("t1", "spec-reader")) == (1, 1)


@pytest.mark.feature("unnamed-reader-recorded")
@pytest.mark.parametrize(
    ("arguments", "recorded"),
    [
        ({"subagent_type": "code-reviewer", "description": "Critic reading of the landed diff"}, ["code-reviewer"]),
        ({"subagent_type": "standards-reader-2", "name": "standards-reader-2"}, ["standards-reader-2"]),
        ({"subagent_type": "code-reviewer", "name": "standards-reader"}, ["standards-reader"]),
    ],
)
def test_a_reader_launched_under_another_name_is_recorded_on_the_ledger_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, str], recorded: list[str]
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    refused = SubagentBudget(launches=0).decide(Call("Agent", {"subagent_type": "code-reviewer"}), ME, state(tmp_path))
    assert (refused.allowed, ledger.writes) == (False, [])
    assert SubagentBudget().decide(Call("Agent", arguments), ME, state(tmp_path)).allowed
    assert ledger.rows.get("t1", {}).get("review_readers") == recorded


@pytest.mark.feature("codex-reader-launch-recorded")
def test_a_codex_reader_launch_records_its_reader_on_the_ledger_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    for reader in ("standards_reader", "spec_reader"):
        launch = {"task_name": reader, "message": "review the change"}
        hook = {"hook_event_name": "PreToolUse", "session_id": "sid-1", "tool_name": "collaborationspawn_agent"}
        payload = json.dumps(normalize_payload({**hook, "tool_input": launch}))
        assert entry.main(["subagents"], io.StringIO(payload), environ, tmp_path) == 0
    assert ledger.rows.get("t1", {}).get("review_readers") == ["spec-reader", "standards-reader"]


@pytest.mark.feature("subagent-recon-scouters")
@pytest.mark.parametrize(
    ("arguments", "kind"),
    [
        ({"task_name": "scouter"}, "scouter"),
        ({"task_name": "scouter", "subagent_type": "general-purpose"}, "general-purpose"),
        ({"task_name": "scouter", "subagent_type": None}, None),
        ({"task_name": "scouter_tests", "name": "scouter"}, None),
        ({"task_name": "recon_scouter"}, None),
        ({"task_name": "Scouter"}, None),
        ({"task_name": ""}, None),
        ({"task_name": None}, None),
        ({"task_name": 7}, None),
        ({"message": "launch a scouter", "name": "scouter"}, None),
        ({"task_name": "standards_reader", "message": "scouter"}, None),
    ],
)
def test_codex_normalization_carries_only_the_exact_scouter_identity(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, object], kind: str | None
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    payload = normalize_payload(
        {"hook_event_name": "PreToolUse", "tool_name": "collaborationspawn_agent", "tool_input": arguments}
    )
    assert payload["tool_name"] == "Agent"
    assert payload["tool_input"].get("subagent_type") == kind


@pytest.mark.feature("subagent-recon-scouters")
def test_codex_recon_scouters_leave_both_review_readers_their_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    hook = {"hook_event_name": "PreToolUse", "session_id": "sid-1", "tool_name": "collaborationspawn_agent"}
    for _ in range(8):
        payload = json.dumps(normalize_payload({**hook, "tool_input": {"task_name": "scouter"}}))
        assert entry.main(["subagents"], io.StringIO(payload), environ, tmp_path) == 0
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "recon-scouters") == 8
    assert budget.spent("t1", "launches") == 0
    write_recon()
    for reader in ("standards_reader", "spec_reader"):
        payload = json.dumps(normalize_payload({**hook, "tool_input": {"task_name": reader}}))
        assert entry.main(["subagents"], io.StringIO(payload), environ, tmp_path) == 0
    assert ledger.rows.get("t1", {}).get("review_readers") == ["spec-reader", "standards-reader"]
    assert budget.spent("t1", "launches") == 2
    payload = json.dumps(normalize_payload({**hook, "tool_input": {"task_name": "scouter"}}))
    assert entry.main(["subagents"], io.StringIO(payload), environ, tmp_path) == 0
    assert budget.spent("t1", "launches") == 3


@pytest.mark.feature("subagent-recon-scouters")
@pytest.mark.parametrize("task_name", ["general_purpose", "scouter_tests", "recon_scouter", "Scouter"])
def test_codex_non_scouter_launches_still_exhaust_the_ordinary_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    payload = normalize_payload(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "collaborationspawn_agent",
            "tool_input": {"task_name": task_name, "name": "scouter", "message": "scouter"},
        }
    )
    call = Call(payload["tool_name"], payload["tool_input"])
    gate = SubagentBudget(launches=1)
    assert gate.decide(call, ME, state(tmp_path)).allowed
    assert not gate.decide(call, ME, state(tmp_path)).allowed
    assert Budget("demo", "subagents", tmp_path).spent("t1", "recon-scouters") == 0


class Unmoved(ReviewLedger):
    def update_task(self, *args: object, **kwargs: object) -> dict:
        return {}


@pytest.mark.feature("review-state-on-ledger")
@pytest.mark.parametrize(
    ("ledger", "error"),
    [
        (Unreachable(), "connection refused"),
        (Refusing(slug="demo"), "ledger demo: server refused: task_update may set only"),
        (Unmoved(slug="demo"), "reader spec-reader not recorded on task t1: its review readers changed under 5 writes"),
    ],
)
def test_a_reader_launch_the_ledger_cannot_take_is_counted_here_reported_and_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ledger: object, error: str
) -> None:
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    decision = SubagentBudget().decide(Call("Agent", {"name": "spec-reader", "prompt": "go"}), ME, state(tmp_path))
    assert decision.allowed
    assert Budget("demo", "subagents", tmp_path).spent("t1", "spec-reader") == 1
    assert [r["kind"] for r in rows(tmp_path)] == ["count"]
    assert capsys.readouterr().err == (
        f"reader launch counted on this machine only, the ledger task did not take it: {error}\n"
    )


class RefusingStandards(ReviewLedger):
    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict,
        by: str = "swarm",
        if_state: tuple[str, ...] = (),
        if_match: dict | None = None,
    ) -> dict:
        if "standards-reader" in fields.get("review_readers", []):
            raise SwarmError("ledger demo: server refused: standards-reader")
        return super().update_task(slug, task_id, fields, by, if_state, if_match)


@pytest.mark.feature("review-state-on-ledger")
def test_one_launch_naming_both_readers_records_the_second_when_the_first_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = RefusingStandards(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    call = Call("Agent", {"name": "spec-reader", "subagent_type": "standards-reader", "prompt": "go"})
    assert SubagentBudget().decide(call, ME, state(tmp_path)).allowed
    assert ledger.rows["t1"]["review_readers"] == ["spec-reader"]
    assert capsys.readouterr().err == (
        "reader launch counted on this machine only, the ledger task did not take it: "
        "ledger demo: server refused: standards-reader\n"
    )


def test_a_refused_reader_launch_is_not_recorded_on_the_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    Budget("demo", "subagents", tmp_path).spend("t1", "spec-reader", 1)
    decision = SubagentBudget(launches=0).decide(Call("Agent", {"name": "spec-reader"}), ME, state(tmp_path))
    assert (decision.allowed, ledger.writes) == (False, [])


def test_a_launch_naming_no_reader_never_reaches_the_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[ReviewLedger] = []

    class Made(ReviewLedger):
        def __init__(self) -> None:
            super().__init__()
            made.append(self)

    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", Made)
    assert SubagentBudget().decide(launch(), ME, state(tmp_path)).allowed
    assert made == []


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_spent_budget_launches_each_reader_the_task_lacks_once_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget(launches=1)
    spec = Call("Agent", {"name": "spec-reader", "prompt": "go"})
    standards = Call("Task", {"subagent_type": "standards-reader"})
    calls = [launch(), spec, spec, launch("anything-else"), standards, standards, launch("Explore", tool="Task")]
    decisions = [gate.decide(call, ME, state(tmp_path)) for call in calls]
    assert [d.allowed for d in decisions] == [True, True, False, False, True, False, False]
    assert {d.reason for d in decisions if not d.allowed} == {
        refusal("demo", "t1", "launches", 1),
        review_refusal("demo", "t1", 2),
    }
    assert ledger.rows["t1"]["review_readers"] == ["spec-reader", "standards-reader"]
    budget = Budget("demo", "subagents", tmp_path)
    assert [budget.spent("t1", name) for name in ("launches", "spec-reader", "standards-reader")] == [1, 1, 1]
    assert [(r["kind"], r["tool"], r["reason"]) for r in rows(tmp_path)] == [
        ("count", "Agent", "sub-agent launches 1 of 1 for task t1"),
        ("count", "Agent", "review reader spec-reader for task t1, launched past the spent budget"),
        ("count", "Task", "review reader standards-reader for task t1, launched past the spent budget"),
    ]


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_spent_budget_refuses_a_reader_the_ledger_task_already_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = ReviewLedger({"t1": {"id": "t1", "review_readers": ["spec-reader"]}}, slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    decision = SubagentBudget(launches=0).decide(Call("Agent", {"name": "spec-reader"}), ME, state(tmp_path))
    assert (decision.allowed, ledger.writes) == (False, [])
    assert Budget("demo", "subagents", tmp_path).spent("t1", "spec-reader") == 0


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_spent_budget_refuses_a_launch_naming_both_readers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget(launches=0)
    Budget("demo", "subagents", tmp_path).spend("t1", "spec-reader", 1)
    call = Call("Agent", {"name": "spec-reader", "subagent_type": "standards-reader", "prompt": "go"})
    assert (gate.decide(call, ME, state(tmp_path)).allowed, ledger.writes) == (False, [])
    assert Budget("demo", "subagents", tmp_path).spent("t1", "standards-reader") == 0


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_spent_budget_with_an_unreadable_ledger_launches_a_reader_this_machine_lacks_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(Unreachable()))
    gate = SubagentBudget(launches=0)
    call = Call("Agent", {"name": "spec-reader", "prompt": "go"})
    assert [gate.decide(call, ME, state(tmp_path)).allowed for _ in range(2)] == [True, False]
    assert Budget("demo", "subagents", tmp_path).spent("t1", "spec-reader") == 1


@pytest.mark.feature("subagent-budget-keeps-readers")
def test_a_spent_budget_refuses_a_reader_another_launch_claimed_while_the_ledger_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = Budget("demo", "subagents", tmp_path)

    def claimed_meanwhile(who: Who) -> list[str]:
        budget.spend(who.task, "spec-reader", 1)
        return []

    monkeypatch.setattr("scripts.gates.subagents.ledger_readers", claimed_meanwhile)
    decision = SubagentBudget(launches=0).decide(Call("Agent", {"name": "spec-reader"}), ME, state(tmp_path))
    assert (decision.allowed, budget.spent("t1", "spec-reader")) == (False, 1)


HANDED_OFF = "this session was handed off"


def hook_call(tool_use_id: str, tool: str = "Agent", **tool_input: str) -> dict[str, Any]:
    return {
        "tool_name": tool,
        "tool_input": tool_input or {"subagent_type": "general-purpose", "prompt": "go"},
        "tool_use_id": tool_use_id,
        "session_id": "engineer-session",
    }


@pytest.fixture
def reader_ledger(monkeypatch: pytest.MonkeyPatch) -> ReviewLedger:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    return ledger


@pytest.fixture
def pre_tool_use(monkeypatch: pytest.MonkeyPatch, reader_ledger: ReviewLedger) -> Callable[..., None]:
    """Run the PreToolUse handler with the subagents gate among its conditions and a quota policy that refuses on request."""
    from hooks import hook_manager
    from hooks.context import conditions, quota_policy

    for name, value in (("", ME.swarm), ("_TASK", ME.task), ("_LANE", ME.lane)):
        monkeypatch.setenv(f"AGENTIHOOKS_SWARM{name}", value)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", ME.name)
    monkeypatch.setattr("hooks.config.QUOTA_POLICY_ENABLED", True)
    monkeypatch.setattr(conditions, "write_guard", lambda *args: None)
    monkeypatch.setattr(hook_manager, "_operator_question", lambda hook: "")
    monkeypatch.setattr("hooks.context.swarm_gates.pretool", lambda *args: None)

    def run(hook: dict[str, Any], refused: bool, gate: SubagentBudget | None = None) -> None:
        def conditions_run_the_gate(payload: dict[str, Any]) -> None:
            assert entry.evaluate(gate or SubagentBudget(), Call.from_payload(payload)) == 0

        monkeypatch.setattr(conditions, "pre_effect", conditions_run_the_gate)
        monkeypatch.setattr(quota_policy, "pretool", lambda *args: (HANDED_OFF if refused else None, None))
        if not refused:
            hook_manager.EVENT_HANDLERS["PreToolUse"](hook)
            return
        with pytest.raises(hook_manager.BlockAction, match=HANDED_OFF):
            hook_manager.EVENT_HANDLERS["PreToolUse"](hook)

    return run


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
@pytest.mark.parametrize("reader", ["standards-reader", "spec-reader", "code-reviewer", "standards-reader-2"])
def test_a_later_refusal_takes_back_the_reader_record_it_added(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger, reader: str
) -> None:
    pre_tool_use(hook_call("toolu_refused_reader", name=reader), refused=True)
    assert reader_ledger.rows["t1"].get("review_readers", []) == []


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_an_admitted_reader_keeps_its_ledger_record(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger
) -> None:
    pre_tool_use(hook_call("toolu_ran_reader", name="spec-reader"), refused=False)
    assert reader_ledger.rows["t1"]["review_readers"] == ["spec-reader"]


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_refused_relaunch_keeps_a_reader_recorded_on_another_machine(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger
) -> None:
    reader_ledger.rows["t1"]["review_readers"] = ["spec-reader"]
    pre_tool_use(hook_call("toolu_prior_reader", name="spec-reader"), refused=True)
    assert reader_ledger.rows["t1"]["review_readers"] == ["spec-reader"]


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_refused_reader_keeps_other_readers_on_the_ledger(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger
) -> None:
    pre_tool_use(hook_call("toolu_prior_reader", name="standards-reader"), refused=False)
    pre_tool_use(hook_call("toolu_refused_reader", name="spec-reader"), refused=True)
    assert reader_ledger.rows["t1"]["review_readers"] == ["standards-reader"]


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_repeated_denial_cleanup_keeps_a_subsequent_admitted_reader(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger
) -> None:
    refused = hook_call("toolu_refused_reader", name="spec-reader")
    pre_tool_use(refused, refused=True)
    pre_tool_use(hook_call("toolu_ran_reader", name="spec-reader"), refused=False)
    denied.released(refused)
    assert reader_ledger.rows["t1"]["review_readers"] == ["spec-reader"]


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_refused_launch_keeps_the_same_reader_a_racing_launch_recorded(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = reader_ledger.update_task

    def update(
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_state: tuple[str, ...] = (),
        if_match: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not reader_ledger.writes:
            reader_ledger.rows["t1"].update(
                review_readers=["spec-reader"], review_reader_launches={"spec-reader": ["toolu_racing_reader"]}
            )
        return original(slug, task_id, fields, by, if_state, if_match)

    monkeypatch.setattr(reader_ledger, "update_task", update)
    pre_tool_use(hook_call("toolu_refused_reader", name="spec-reader"), refused=True)
    assert reader_ledger.rows["t1"]["review_readers"] == ["spec-reader"]
    assert reader_ledger.rows["t1"]["review_reader_launches"] == {"spec-reader": ["toolu_racing_reader"]}


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
@pytest.mark.parametrize("reverse", [False, True])
def test_two_overlapping_refused_readers_leave_no_record(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger, reverse: bool
) -> None:
    calls = [hook_call(call, name="spec-reader") for call in ("toolu_first_reader", "toolu_second_reader")]
    for call in calls:
        assert entry.evaluate(SubagentBudget(), Call.from_payload(call)) == 0
    for call in reversed(calls) if reverse else calls:
        denied.released(call)
    assert reader_ledger.rows["t1"]["review_readers"] == []
    assert reader_ledger.rows["t1"]["review_reader_launches"] == {}


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_launch_a_later_guard_refuses_leaves_the_launch_count_unchanged(pre_tool_use: Callable[..., None]) -> None:
    for call in ("toolu_a", "toolu_b", "toolu_c"):
        pre_tool_use(hook_call(call), refused=True, gate=SubagentBudget(launches=1))
        assert Budget("demo", "subagents").spent("t1", "launches") == 0
    assert [row["kind"] for row in rows(swarm_home())] == ["count"] * 3


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_an_admitted_launch_counts_once_beside_a_refused_one(pre_tool_use: Callable[..., None]) -> None:
    pre_tool_use(hook_call("toolu_a"), refused=False)
    assert Budget("demo", "subagents").spent("t1", "launches") == 1
    pre_tool_use(hook_call("toolu_b"), refused=True)
    assert Budget("demo", "subagents").spent("t1", "launches") == 1


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
@pytest.mark.parametrize(
    ("hook", "launches", "counters"),
    [
        (hook_call("toolu_a", subagent_type="scouter"), 8, ("recon-scouters",)),
        (hook_call("toolu_a", tool="SendMessage", to="helper"), 8, ("continuations",)),
        (hook_call("toolu_a", name="spec-reader"), 8, ("launches", "reviews", "spec-reader")),
        (hook_call("toolu_a", name="spec-reader"), 0, ("reviews", "spec-reader")),
    ],
)
def test_a_refused_call_gives_back_every_counter_it_spent(
    pre_tool_use: Callable[..., None], hook: dict[str, Any], launches: int, counters: tuple[str, ...]
) -> None:
    budget = Budget("demo", "subagents")
    pre_tool_use(hook, refused=True, gate=SubagentBudget(launches=launches))
    assert [budget.path("t1", counter).read_text() for counter in counters] == ["0"] * len(counters)


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_refused_relaunch_of_a_reader_keeps_the_count_of_its_first_launch(
    pre_tool_use: Callable[..., None], reader_ledger: ReviewLedger
) -> None:
    pre_tool_use(hook_call("toolu_a", name="spec-reader"), refused=False)
    pre_tool_use(hook_call("toolu_b", name="spec-reader"), refused=True)
    budget = Budget("demo", "subagents")
    assert [budget.spent("t1", counter) for counter in ("launches", "reviews", "spec-reader")] == [1, 1, 1]
    assert reader_ledger.rows["t1"]["review_readers"] == ["spec-reader"]


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_a_refused_launch_without_a_tool_use_id_stays_counted(pre_tool_use: Callable[..., None]) -> None:
    pre_tool_use(hook_call(""), refused=True)
    assert Budget("demo", "subagents").spent("t1", "launches") == 1


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_every_gate_that_spends_a_budget_gives_back_a_denied_call() -> None:
    gates = Path(denied.__file__).parent
    spending = {f"scripts.gates.{path.stem}" for path in gates.glob("*.py") if ".spend(" in path.read_text()}
    given_back = {value.__module__ for value in vars(denied).values() if isinstance(value, type)}
    assert {"scripts.gates.reruns", "scripts.gates.subagents"} <= spending <= given_back


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_the_live_check_passes_here_and_fails_once_a_refused_launch_keeps_its_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert refused_launch_budget.given_back()
    monkeypatch.setattr("scripts.gates.denied.released", lambda payload: None)
    assert not refused_launch_budget.given_back()


@pytest.mark.feature("subagent-budget-counts-admitted-launches")
def test_the_reader_record_check_detects_a_missing_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    assert reader_records.returned()
    monkeypatch.setattr("scripts.gates.denied.release_readers", lambda *args: None)
    assert not reader_records.returned()
