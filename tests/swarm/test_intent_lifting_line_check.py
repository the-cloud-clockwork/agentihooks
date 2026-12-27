"""The fresh session check of the line a refused close asks for answers no once a finding names another line."""

import re
from unittest.mock import patch

import pytest

from scripts.feature_checks import intent_lifting_line
from scripts.gates import intent
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_kinds

pytestmark = pytest.mark.unit


@pytest.mark.feature("intent-check-scope-ruling")
def test_the_registered_check_passes_on_the_installed_gate() -> None:
    assert fresh_proof.CHECKS["intent-lifting-line"] is intent_lifting_line.named
    assert intent_lifting_line.named() is True


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("finding", ["added_scope", "missing_work", "weakened"])
def test_the_check_fails_once_a_finding_names_both_lines(finding: str) -> None:
    with patch.dict(intent.LIFTS, {finding: "In scope: or Covered:"}):
        assert intent_lifting_line.named() is False


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_the_check_fails_once_a_commit_link_is_read_as_a_pull_request() -> None:
    with patch.object(ledger_kinds, "COMMIT_LINK", re.compile("no link")):
        assert intent_lifting_line.named() is False
