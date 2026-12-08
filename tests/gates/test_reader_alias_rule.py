import io
import json
from pathlib import Path

import pytest

from hooks.targets.normalizer import normalize_payload
from scripts.gates import Call, entry, log, modes, subagents
from scripts.gates.budget import Budget
from scripts.gates.subagents import SubagentBudget
from scripts.gates.verdicts import Verdicts
from tests.gates.test_subagents import ME
from tests.swarm.client_class import client_class
from tests.swarm.review_ledger import ReviewLedger

SPELLINGS = [
    ("standards-reader", "standards-reader"),
    ("standards_reader", "standards-reader"),
    ("/root/standards_reader", "standards-reader"),
    ("spec-reader", "spec-reader"),
    ("spec_reader", "spec-reader"),
    ("/root/spec_reader", "spec-reader"),
]


@pytest.mark.feature("reader-alias-rule")
@pytest.mark.parametrize(("spelling", "reader"), SPELLINGS)
def test_a_continuation_counts_against_the_reader_its_launch_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, reader: str
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget()
    state = Verdicts("demo", "subagents", tmp_path)
    budget = Budget("demo", "subagents", tmp_path)
    assert gate.decide(Call("Agent", {"name": spelling}), ME, state).allowed
    assert gate.decide(Call("SendMessage", {"target": spelling}), ME, state).allowed
    assert log.recent("demo", home=tmp_path)[-1]["reason"] == f"mandated {reader} continuation for task t1, not counted"
    assert ledger.rows.get("t1", {}).get("review_readers") == [reader]
    assert budget.spent("t1", reader) == 1
    assert budget.spent("t1", "launches") == 1
    assert budget.spent("t1", "continuations") == 0


@pytest.mark.feature("reader-alias-rule")
@pytest.mark.parametrize(
    ("task_name", "reader"), [("standards_reader", "standards-reader"), ("spec_reader", "spec-reader")]
)
def test_a_codex_reader_continuation_counts_against_its_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_name: str, reader: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    calls = [
        ("collaborationspawn_agent", {"task_name": task_name, "message": "review the change"}),
        ("collaborationsend_message", {"target": f"/root/{task_name}", "message": "re-review"}),
        ("collaborationfollowup_task", {"target": f"/root/{task_name}", "message": "close"}),
    ]
    for tool, arguments in calls:
        payload = normalize_payload(
            {"hook_event_name": "PreToolUse", "session_id": "sid-1", "tool_name": tool, "tool_input": arguments}
        )
        assert entry.main(["subagents"], io.StringIO(json.dumps(payload)), environ, tmp_path) == 0
    assert [row["reason"] for row in log.recent("demo", home=tmp_path)[-2:]] == [
        f"mandated {reader} continuation for task t1, not counted"
    ] * 2
    assert ledger.rows.get("t1", {}).get("review_readers") == [reader]
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", reader) == 1
    assert budget.spent("t1", "continuations") == 0


@pytest.mark.feature("reader-alias-rule")
@pytest.mark.parametrize(
    ("value", "alias"),
    [
        ("standards-reader", "standards-reader"),
        ("standards_reader", "standards-reader"),
        ("/root/spec_reader", "spec-reader"),
        ("root/parent/spec-reader", "spec-reader"),
        ("spec_reader/", ""),
        ("scouter", "scouter"),
        ("validity_scouter", "validity-scouter"),
        ("Standards_Reader", "Standards-Reader"),
        (42, ""),
        (None, ""),
    ],
)
def test_one_alias_rule_reads_every_spelling(value: object, alias: str) -> None:
    assert subagents.agent_alias(value) == alias
