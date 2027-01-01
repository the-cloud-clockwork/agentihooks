"""The registered check of the gate to main fails once two producers or none post the required gate, and holds with
the lab alone and, on the way back, with the promotion script alone."""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from scripts.feature_checks import promotion_producer
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

READER = (
    "const GRADE = 'Gate — Required';\nmodule.exports = github => github.rest.checks.listForRef({ name: GRADE });\n"
)
POSTER = "const GRADE = 'Gate — Required';\nmodule.exports = github => github.rest.repos.createCommitStatus({});\n"


def _checkout(root: Path, flag: bool, script: str) -> Path:
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/scripts").mkdir()
    (root / ".github/workflows/promote.yml").write_text(yaml.safe_dump({"on": "workflow_call", "jobs": {}}))
    (root / ".github/scripts/promote.cjs").write_text(script)
    (root / "delivery.yaml").write_text(yaml.safe_dump({"lab": {"authoritative": [], "gate_required": flag}}))
    return root


@pytest.mark.parametrize(
    ("flag", "script", "held"),
    [(True, READER, True), (False, POSTER, True), (True, POSTER, False), (False, READER, False)],
    ids=["lab-alone", "script-alone", "lab-and-script", "none"],
)
@pytest.mark.feature("promotion-gate-producer-count")
def test_the_producer_check_holds_with_one_producer_and_fails_with_two_or_none(
    tmp_path: Path, flag: bool, script: str, held: bool
) -> None:
    check = promotion_producer.one
    assert fresh_proof.CHECKS["promotion-gate-producer-count"] is check
    assert check()
    with patch.object(promotion_producer, "ROOT", _checkout(tmp_path, flag, script)):
        assert check() is held
