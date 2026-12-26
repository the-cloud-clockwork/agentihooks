"""The fresh session check that a landing of only Semgrep rules and test retirements closes without a check."""

import pytest

from scripts.feature_checks import rule_landing_closes
from scripts.swarm import done_gate, fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize(
    "folder", [".semgrep/", ".semgrep-guards/", ".semgrep-incidents/", "test-retirements/", "mutation-clearances/"]
)
def test_the_rule_landing_check_fails_once_one_folder_asks_for_a_check(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    check = fresh_proof.CHECKS["rule-landing-closes"]
    assert check is rule_landing_closes.closes
    assert check()
    monkeypatch.setattr(done_gate, "UNSEEN", tuple(name for name in done_gate.UNSEEN if name != folder))
    assert not check()


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("folder", ["hooks/", "scripts/ci_mutation/"])
def test_the_rule_landing_check_fails_once_code_a_session_runs_needs_none(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    monkeypatch.setattr(done_gate, "UNSEEN", (*done_gate.UNSEEN, folder))
    assert not fresh_proof.CHECKS["rule-landing-closes"]()
