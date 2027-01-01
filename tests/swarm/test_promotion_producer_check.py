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


WORKFLOW = {"on": "workflow_call", "jobs": {}}
POSTING_WORKFLOW = {**WORKFLOW, "env": {"GRADE": "Gate — Required"}, "run": "github.rest.checks.create({})"}


def _checkout(root: Path, delivery: str | None, scripts: dict[str, str], workflow: dict[str, object]) -> Path:
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/scripts").mkdir()
    (root / ".github/workflows/promote.yml").write_text(yaml.safe_dump(workflow, allow_unicode=True))
    for name, script in scripts.items():
        (root / ".github/scripts" / name).write_text(script)
    if delivery is not None:
        (root / "delivery.yaml").write_text(delivery)
    return root


def _lab(flag: bool) -> str:
    return yaml.safe_dump({"lab": {"authoritative": [], "gate_required": flag}})


@pytest.mark.feature("promotion-gate-producer-count")
def test_the_producer_check_is_registered_and_holds_on_this_checkout() -> None:
    assert fresh_proof.CHECKS["promotion-gate-producer-count"] is promotion_producer.one
    assert promotion_producer.one()


@pytest.mark.parametrize(
    ("delivery", "scripts", "workflow", "held"),
    [
        (_lab(True), {"promote.cjs": READER}, WORKFLOW, True),
        (_lab(False), {"promote.cjs": POSTER}, WORKFLOW, True),
        (_lab(True), {"promote.cjs": POSTER}, WORKFLOW, False),
        (_lab(False), {"promote.cjs": READER}, WORKFLOW, False),
        (_lab(False), {"promote.cjs": POSTER, "release.cjs": POSTER}, WORKFLOW, False),
        (_lab(False), {"promote.cjs": READER}, POSTING_WORKFLOW, True),
        (_lab(True), {"promote.cjs": READER}, POSTING_WORKFLOW, False),
        (None, {"promote.cjs": POSTER}, WORKFLOW, True),
        (None, {"promote.cjs": READER}, WORKFLOW, False),
        ("", {"promote.cjs": POSTER}, WORKFLOW, True),
    ],
    ids=[
        "lab-alone",
        "script-alone",
        "lab-and-script",
        "none",
        "two-scripts",
        "workflow-alone",
        "lab-and-workflow",
        "no-delivery-file-script-alone",
        "no-delivery-file-none",
        "empty-delivery-file-script-alone",
    ],
)
@pytest.mark.feature("promotion-gate-producer-count")
def test_the_producer_check_holds_with_one_producer_and_fails_with_two_or_none(
    tmp_path: Path, delivery: str | None, scripts: dict[str, str], workflow: dict[str, object], held: bool
) -> None:
    with patch.object(promotion_producer, "ROOT", _checkout(tmp_path, delivery, scripts, workflow)):
        assert promotion_producer.one() is held
