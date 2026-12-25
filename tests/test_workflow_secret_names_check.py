"""The fresh session check that the secret guard passes a named workflow secret and refuses a value beside it."""

import re

import pytest

from hooks import secrets
from scripts.feature_checks import workflow_secret_names
from scripts.swarm import fresh_proof

CHECK = "workflow-secret-names"


@pytest.mark.feature("guardrails.workflow-secret-names")
def test_the_check_passes_on_the_guard_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is workflow_secret_names.told_apart
    assert workflow_secret_names.told_apart() is True


@pytest.mark.feature("guardrails.workflow-secret-names")
@pytest.mark.parametrize("fault", ["declaration-refused", "nothing-refused"])
def test_the_check_refuses_a_guard_that_gets_a_side_wrong(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    check = fresh_proof.CHECKS[CHECK]
    if fault == "declaration-refused":
        monkeypatch.setattr(secrets, "_DECLARATION_RE", re.compile(r"(?!)"))
    else:
        monkeypatch.setattr(secrets, "_STANDARD_PATTERNS", [])
    assert check() is False
