import pytest

from scripts.swarm.health import report

FINDING = {
    "kind": "stale-claim",
    "subject": "t9",
    "summary": "claimed with no ledger change",
    "evidence": ["45 minutes since the last change", "claimed by engineer@a-1"],
    "threshold": "30 minutes",
    "id": "stale-claim/t9",
    "verdict": None,
}


@pytest.mark.feature("swarm-status-no-judged-line")
def test_a_judged_finding_is_counted_with_no_judged_line() -> None:
    judged = {**FINDING, "verdict": {"value": "false-positive"}}
    assert report.text([]) == ""
    assert report.text([FINDING, judged]) == "findings  stale-claim 2\n"
