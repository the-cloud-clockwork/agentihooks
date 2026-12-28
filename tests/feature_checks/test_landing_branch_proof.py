from typing import Any

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import fresh_checks_proof
from scripts.feature_checks import landing_branch_proof
from scripts.swarm import fresh_proof


@pytest.mark.feature("landing-current-branch-proof")
def test_the_registered_check_observes_current_branch_and_generated_head_proofs() -> None:
    assert fresh_proof.CHECKS["landing-current-branch-proof"] is landing_branch_proof.observes
    assert landing_branch_proof.observes()


@pytest.mark.feature("landing-current-branch-proof")
def test_the_check_fails_when_branch_lookup_uses_the_old_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    original = ci_prepush._fresh_checks_command

    def old(root: Any, base: str, branch: str) -> list[str]:
        return original(root, base, ci_prepush._fragment_branch(root, base))

    monkeypatch.setattr(ci_prepush, "_fresh_checks_command", old)
    assert not landing_branch_proof.observes()


@pytest.mark.feature("landing-current-branch-proof")
def test_the_check_fails_when_generated_head_proofs_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh_checks_proof, "refusals", lambda *args: {fresh_checks_proof.TEST: "missing"})
    assert not landing_branch_proof.observes()
