"""The refusal about a missing session check stays short, and one that only waits for the next build raises no alert."""

from typing import Any

import pytest

from scripts.feature_checks import short_check_refusal
from scripts.swarm import fresh_proof
from tests.swarm.test_close_reads_github_unlocked import Closing, closing
from tests.swarm.test_fresh_proof import redis
from tests.swarm.test_tests_only_proof import proof

_fixture = closing, proof
LISTED = "agentihooks ledger fresh-checks"
KNOWN = "fresh-receipt-rule"
UNKNOWN = "registered-by-a-newer-build"
MANY = [f"made-up-lab-check-number-{number}" for number in range(800)]
CLOSE = [f"refusal-names-command-{number}" for number in range(6)]
TASK = {"id": "t-check-refusal-names-command", "title": "The refusal names the command", "change": "fix"}


@pytest.fixture
def many(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh_proof, "CHECKS", dict.fromkeys([*MANY, *CLOSE], lambda: True))
    monkeypatch.setattr(fresh_proof, "_read", lambda path: {"type": "file"})


def refused(**fields: Any) -> str:
    return fresh_proof.require(redis(), "probe", {**TASK, **fields}, landing=lambda task: None)


@pytest.mark.feature("check-refusal-names-command")
def test_the_refusal_names_the_command_and_the_five_closest_checks(many: None) -> None:
    text = refused()
    assert text.startswith(f"a fix {fresh_proof.NAMELESS}")
    assert LISTED in text
    assert [name for name in CLOSE if name in text] == CLOSE[:5]
    assert "made-up-lab" not in text
    assert len(text) < 600


@pytest.mark.feature("check-refusal-names-command")
def test_a_task_that_shares_no_word_gets_the_command_alone(many: None) -> None:
    text = refused(id="t1", title="")
    assert LISTED in text
    assert not any(name in text for name in (*MANY, *CLOSE))


@pytest.mark.feature("check-refusal-names-command")
def test_an_unmarked_landing_names_the_command_too(many: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh_proof, "_loaded", lambda repo: True)
    monkeypatch.setattr(fresh_proof, "_read", lambda path: [{"filename": "scripts/product.py"}])
    text = fresh_proof.unmarked({**TASK, "change": "", "pr_url": "https://github.com/o/r/pull/7"})
    assert fresh_proof.NAMELESS in text and LISTED in text and "scripts/product.py" in text
    assert "made-up-lab" not in text
    assert len(text) < 600


@pytest.mark.feature("check-refusal-names-command")
def test_a_named_check_this_build_lacks_gets_one_plain_line(many: None) -> None:
    text = refused(fresh_check=UNKNOWN)
    assert fresh_proof.NAMELESS in text and f"{UNKNOWN} is not in this build yet" in text
    assert "\n" not in text and LISTED not in text
    assert len(text) < 300


@pytest.mark.feature("check-refusal-names-command")
@pytest.mark.parametrize(("check", "alerts"), [(UNKNOWN, 0), ("", 1), (KNOWN, 1)])
def test_only_a_close_that_waits_for_the_next_build_raises_no_alert(
    closing: Closing, proof: dict[str, Any], check: str, alerts: int
) -> None:
    proof["files"].append({"filename": "scripts/product.py"})
    closing.mark(fresh_check=check)
    reply = closing.close()
    assert len(reply["rejected"]) == 1
    document = closing.repository.export_document("large")
    assert next(task for task in document["tasks"] if task["id"] == "t2")["state"] != "done"
    raised = [alert for alert in document.get("alerts", []) if alert.get("item") == "tasks/t2"]
    assert len(raised) == alerts


@pytest.mark.feature("check-refusal-names-command")
def test_the_named_command_runs_without_a_slug_or_a_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_ledger import ledger

    monkeypatch.setattr("sys.argv", LISTED.split()[1:])
    ledger.main()
    assert KNOWN in capsys.readouterr().out.splitlines()
    monkeypatch.setattr("sys.argv", [*LISTED.split()[1:], "--served"])
    with pytest.raises(SystemExit, match="--slug and --as are required"):
        ledger.main()


@pytest.mark.feature("check-refusal-names-command")
def test_the_session_check_fails_when_the_list_or_the_alert_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import ledger_alerts

    assert short_check_refusal.holds()
    with monkeypatch.context() as broken:
        broken.setattr(fresh_proof, "_naming_hint", lambda task: ", ".join(sorted(fresh_proof.CHECKS)))
        assert not short_check_refusal.holds()
    with monkeypatch.context() as broken:
        broken.setattr(ledger_alerts, "awaits_build", lambda text: False)
        assert not short_check_refusal.holds()
