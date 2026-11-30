"""Gate Protected grades a pull request again when its body is edited, and a title or base edit never cancels a grade.

The concurrency group and the grade job condition are evaluated with the lab's GitHub expression subset, where an
absent ``changes.body`` reads as null and a present one as a non empty value.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_lab import expressions

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _workflow() -> dict[Any, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/gate-protected.yml").read_text(encoding="utf-8"))


def _event(action: str, body_changed: bool) -> dict[str, str]:
    return {
        "github.event.pull_request.number": "42",
        "github.event.action": action,
        "github.event.changes.body": "previous body" if body_changed else "",
    }


@pytest.mark.feature("gate-protected-grades-an-edited-body")
def test_a_new_head_grades_in_the_pull_request_group_and_cancels_the_grade_in_flight() -> None:
    concurrency = _workflow()["concurrency"]
    assert concurrency["cancel-in-progress"] is True
    assert expressions.interpolate(concurrency["group"], _event("synchronize", False)) == "gate-protected-42"


@pytest.mark.feature("gate-protected-grades-an-edited-body")
@pytest.mark.parametrize(
    ("action", "body_changed", "group"),
    [
        ("opened", False, "gate-protected-42"),
        ("synchronize", False, "gate-protected-42"),
        ("reopened", False, "gate-protected-42"),
        ("edited", True, "gate-protected-42"),
        ("edited", False, "gate-protected-42-metadata"),
    ],
)
def test_only_an_edit_that_leaves_the_body_alone_waits_in_the_metadata_group(
    action: str, body_changed: bool, group: str
) -> None:
    concurrency = _workflow()["concurrency"]
    assert expressions.interpolate(concurrency["group"], _event(action, body_changed)) == group


@pytest.mark.feature("gate-protected-grades-an-edited-body")
@pytest.mark.parametrize(
    ("action", "body_changed", "grades"),
    [
        ("opened", False, True),
        ("synchronize", False, True),
        ("reopened", False, True),
        ("edited", True, True),
        ("edited", False, False),
    ],
)
def test_an_edit_grades_the_head_again_only_when_the_body_changed(
    action: str, body_changed: bool, grades: bool
) -> None:
    workflow = _workflow()
    assert action in workflow[True]["pull_request_target"]["types"]
    assert expressions.holds(workflow["jobs"]["grade"].get("if", ""), _event(action, body_changed)) is grades
