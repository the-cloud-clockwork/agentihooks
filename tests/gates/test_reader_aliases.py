import io
import json
from pathlib import Path

import pytest

from hooks.targets.normalizer import normalize_payload
from scripts.gates import Call, Who, entry, modes
from scripts.gates.budget import Budget
from scripts.gates.subagents import SubagentBudget
from scripts.gates.verdicts import Verdicts
from tests.swarm.client_class import client_class
from tests.swarm.review_ledger import ReviewLedger

ME = Who(name="engineer@1-1", swarm="demo", lane="eng", task="t1")


@pytest.mark.feature("codex-reader-aliases")
@pytest.mark.parametrize("reader", ["standards-reader", "spec-reader"])
@pytest.mark.parametrize("field", ["name", "subagent_type"])
@pytest.mark.parametrize("separator", ["-", "_"])
def test_reader_spellings_share_canonical_records_and_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, field: str, separator: str
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget()
    state = Verdicts("demo", "subagents", tmp_path)
    call = Call("Agent" if field == "name" else "Task", {field: reader.replace("-", separator)})
    assert gate.decide(call, ME, state).allowed
    assert gate.decide(call, ME, state).allowed
    assert ledger.rows.get("t1", {}).get("review_readers") == [reader]
    assert len(ledger.writes) == 1
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "launches") == 2
    assert budget.spent("t1", reader) == 1
    assert budget.spent("t1", reader.replace("-", "_")) == 0


@pytest.mark.feature("codex-reader-aliases")
@pytest.mark.parametrize("reader", ["standards-reader", "spec-reader"])
@pytest.mark.parametrize("separator", ["-", "_"])
def test_mixed_reader_spellings_share_one_owed_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, separator: str
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget(launches=1)
    state = Verdicts("demo", "subagents", tmp_path)
    ordinary = Call("Agent", {"name": "helper"})
    assert gate.decide(ordinary, ME, state).allowed
    mixed = Call("Agent", {"name": reader.replace("-", separator), "subagent_type": reader})
    assert gate.decide(mixed, ME, state).allowed
    assert not gate.decide(Call("Agent", {"name": reader}), ME, state).allowed
    assert not gate.decide(Call("Task", {"subagent_type": reader.replace("-", "_")}), ME, state).allowed
    assert not gate.decide(ordinary, ME, state).allowed
    assert ledger.rows.get("t1", {}).get("review_readers") == [reader]
    assert len(ledger.writes) == 1
    budget = Budget("demo", "subagents", tmp_path)
    assert budget.spent("t1", "launches") == 1
    assert budget.spent("t1", reader) == 1
    assert budget.spent("t1", reader.replace("-", "_")) == 0


@pytest.mark.feature("codex-reader-aliases")
@pytest.mark.parametrize("name", [None, 0, "helper", "standards_reader_more", "spec_reader_extra"])
def test_nonreader_names_keep_the_ordinary_launch_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str | int | None
) -> None:
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    gate = SubagentBudget(launches=1)
    state = Verdicts("demo", "subagents", tmp_path)
    call = Call("Agent", {"name": name})
    assert gate.decide(call, ME, state).allowed
    assert not gate.decide(call, ME, state).allowed
    assert ledger.writes == []
    assert Budget("demo", "subagents", tmp_path).spent("t1", "launches") == 1


@pytest.mark.feature("codex-reader-aliases")
@pytest.mark.parametrize("reader", ["standards_reader", "spec_reader"])
def test_codex_launch_with_an_existing_name_records_the_canonical_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setattr(modes, "swarm_gates", lambda swarm, environ: {})
    ledger = ReviewLedger(slug="demo")
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", client_class(ledger))
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": ME.name, "AGENTIHOOKS_SWARM_TASK": "t1"}
    payload = normalize_payload(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "sid-1",
            "tool_name": "collaborationspawn_agent",
            "tool_input": {"task_name": reader, "name": reader, "message": "review the change"},
        }
    )
    assert entry.main(["subagents"], io.StringIO(json.dumps(payload)), environ, tmp_path) == 0
    assert ledger.rows.get("t1", {}).get("review_readers") == [reader.replace("_", "-")]
