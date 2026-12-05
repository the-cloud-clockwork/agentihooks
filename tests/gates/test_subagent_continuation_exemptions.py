import io
import json
from pathlib import Path

import pytest

from hooks.targets.normalizer import normalize_payload
from scripts.gates import Call, entry, log, modes
from scripts.gates.budget import Budget
from scripts.gates.subagents import SubagentBudget
from scripts.gates.verdicts import Verdicts
from tests.gates.test_subagents import ME, write_recon
from tests.swarm.client_class import client_class
from tests.swarm.review_ledger import ReviewLedger


def spend_continuations(gate: SubagentBudget, state: Verdicts) -> None:
    for _ in range(8):
        assert gate.decide(Call("SendMessage", {"recipient": "worker"}), ME, state).allowed


@pytest.mark.feature("subagent-mandated-continuations")
@pytest.mark.parametrize("field", ["recipient", "target", "to", "name", "subagent_type"])
def test_recon_continuations_preserve_the_shared_and_recon_launch_budgets(tmp_path: Path, field: str) -> None:
    gate = SubagentBudget()
    state = Verdicts("demo", "subagents", tmp_path)
    budget = Budget("demo", "subagents", tmp_path)
    spend_continuations(gate, state)
    for _ in range(9):
        assert gate.decide(Call("SendMessage", {field: "scouter"}), ME, state).allowed
    counted = log.recent("demo", home=tmp_path)
    assert len(counted) == 17
    assert [{key: row[key] for key in ("gate", "kind", "agent", "task", "tool", "reason")} for row in counted[8:]] == [
        {
            "gate": "subagents",
            "kind": "count",
            "agent": "engineer@1-1",
            "task": "t1",
            "tool": "SendMessage",
            "reason": "mandated scouter continuation for task t1, not counted",
        }
    ] * 9
    assert budget.spent("t1", "continuations") == 8
    assert budget.spent("t1", "recon-scouters") == 0
    assert budget.spent("t1", "launches") == 0
    for _ in range(8):
        assert gate.decide(Call("Agent", {"subagent_type": "scouter"}), ME, state).allowed
    assert budget.spent("t1", "recon-scouters") == 8
    write_recon()
    assert not gate.decide(Call("SendMessage", {field: "scouter"}), ME, state).allowed
    assert not gate.decide(Call("SendMessage", {"recipient": "worker"}), ME, state).allowed


@pytest.mark.feature("subagent-mandated-continuations")
@pytest.mark.parametrize("reader", ["standards-reader", "spec-reader"])
@pytest.mark.parametrize("field", ["recipient", "target", "to", "name", "subagent_type"])
def test_recorded_reader_continuations_preserve_launch_entitlements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, field: str
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget(launches=1)
    state = Verdicts("demo", "subagents", tmp_path)
    budget = Budget("demo", "subagents", tmp_path)
    assert gate.decide(Call("Agent", {"name": reader}), ME, state).allowed
    recorded = ledger.rows["t1"]["review_readers"].copy()
    spend_continuations(gate, state)
    for _ in range(9):
        assert gate.decide(Call("SendMessage", {field: reader}), ME, state).allowed
    assert budget.spent("t1", "continuations") == 8
    assert budget.spent("t1", "launches") == 1
    assert budget.spent("t1", reader) == 1
    assert ledger.rows["t1"]["review_readers"] == recorded
    assert not gate.decide(Call("Agent", {"name": reader}), ME, state).allowed
    assert not gate.decide(Call("SendMessage", {"recipient": "worker"}), ME, state).allowed


@pytest.mark.feature("subagent-mandated-continuations")
@pytest.mark.parametrize("reader", ["standards-reader", "spec-reader"])
def test_reader_messages_do_not_claim_an_owed_launch(tmp_path: Path, reader: str) -> None:
    gate = SubagentBudget(launches=0)
    state = Verdicts("demo", "subagents", tmp_path)
    budget = Budget("demo", "subagents", tmp_path)
    spend_continuations(gate, state)
    assert gate.decide(Call("SendMessage", {"recipient": reader}), ME, state).allowed
    assert budget.spent("t1", reader) == 0
    assert gate.decide(Call("Agent", {"name": reader}), ME, state).allowed
    assert budget.spent("t1", reader) == 1


@pytest.mark.feature("subagent-mandated-continuations")
@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"recipient": "worker", "message": "scouter spec-reader"},
        {"recipient": "worker", "name": "spec-reader"},
        {"recipient": "scouter-more"},
        {"recipient": "Scouter"},
        {"target": "scouter_tests"},
        {"target": "spec_reader_more"},
        {"target": 42},
    ],
)
def test_other_continuations_are_still_refused_after_eight(tmp_path: Path, arguments: dict[str, object]) -> None:
    gate = SubagentBudget()
    state = Verdicts("demo", "subagents", tmp_path)
    spend_continuations(gate, state)
    assert not gate.decide(Call("SendMessage", arguments), ME, state).allowed
    assert Budget("demo", "subagents", tmp_path).spent("t1", "continuations") == 8


@pytest.mark.feature("subagent-mandated-continuations")
@pytest.mark.parametrize("tool", ["collaborationsend_message", "collaborationfollowup_task"])
@pytest.mark.parametrize("target", ["scouter", "spec_reader", "/root/standards_reader"])
def test_codex_mandated_continuations_pass_the_gate_after_eight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    state = Verdicts("demo", "subagents", tmp_path)
    spend_continuations(SubagentBudget(), state)
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    payload = normalize_payload({"tool_name": tool, "tool_input": {"target": target, "message": "continue"}})
    assert entry.main(["subagents"], io.StringIO(json.dumps(payload)), environ, tmp_path) == 0
    assert Budget("demo", "subagents", tmp_path).spent("t1", "continuations") == 8
