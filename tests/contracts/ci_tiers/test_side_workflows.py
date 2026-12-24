import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
HEADING = "## Workflow inventory\n"
ROW = re.compile(r"^\| `([\w-]+\.yml)` \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", re.MULTILINE)
UNCALLED = {"runner-trust.yml"}


def _workflow(name: str) -> dict[Any, Any]:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _triggers(name: str) -> set[str]:
    workflow = _workflow(name)
    return set(workflow.get("on") or workflow[True])


def _called(name: str) -> set[str]:
    uses = [str(job.get("uses", "")) for job in _workflow(name)["jobs"].values()]
    return {Path(use.partition("@")[0]).name for use in uses if "/.github/workflows/" in use}


def _rows() -> list[tuple[str, ...]]:
    section = (ROOT / "docs/ci-timing.md").read_text().partition(HEADING)[2].partition("\n## ")[0]
    return ROW.findall(section)


@pytest.mark.feature("workflow-inventory-names-every-starter")
@pytest.mark.parametrize("name", ["tick-equivalence.yml", "feature-suite.yml"])
def test_a_side_workflow_stays_dispatchable_and_never_holds_a_pull_request_into_dev(name: str) -> None:
    assert "workflow_dispatch" in _triggers(name)
    assert name not in _called("writer-lock.yml")


@pytest.mark.feature("workflow-inventory-names-every-starter")
def test_the_inventory_lists_every_workflow_once_with_its_trigger_caller_verdict_and_run() -> None:
    rows = _rows()
    assert sorted(row[0] for row in rows) == sorted(path.name for path in WORKFLOWS.glob("*.yml"))
    assert [row for row in rows if not all(cell.strip() for cell in row)] == []


@pytest.mark.feature("workflow-inventory-names-every-starter")
def test_a_workflow_that_only_others_call_has_a_caller_the_inventory_names() -> None:
    callers: dict[str, set[str]] = {}
    for path in WORKFLOWS.glob("*.yml"):
        for called in _called(path.name):
            callers.setdefault(called, set()).add(path.name)
    only_called = {path.name for path in WORKFLOWS.glob("*.yml") if _triggers(path.name) == {"workflow_call"}}
    named = {row[0]: set(re.findall(r"`([\w-]+\.yml)`", row[2])) for row in _rows()}
    assert only_called - set(callers) == UNCALLED
    assert [name for name in sorted(only_called - UNCALLED) if not named[name] & callers[name]] == []
