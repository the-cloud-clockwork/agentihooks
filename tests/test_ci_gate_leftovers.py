from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("gate-removes-unreachable-push-reuse")
def test_tests_has_no_push_trigger_or_push_only_steps_or_unit_copy_paths() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    assert set(workflow.get("on", workflow.get(True))) == {"pull_request", "merge_group", "workflow_dispatch"}
    for name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            condition = step.get("if", "")
            assert not (
                "github.event_name == 'push'" in condition
                and "||" not in condition
                and "github.event_name == 'workflow_dispatch'" not in condition
            ), (name, step)
    text = (ROOT / ".github/workflows/test.yml").read_text()
    for obsolete in (
        "ci_dev_reuse",
        "ci_unit_copy",
        "UNIT_SOURCE",
        "needs.select.outputs.source",
        "needs.split.outputs.source",
        "outputs.queue_legs",
    ):
        assert obsolete not in text
    assert not (ROOT / "scripts/ci_dev_reuse.py").exists()
    assert not (ROOT / "scripts/ci_unit_copy.py").exists()
