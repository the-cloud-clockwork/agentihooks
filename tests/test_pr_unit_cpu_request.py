from pathlib import Path
from typing import Any

import pytest
import yaml


def _step(job: str) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    return next(step for step in workflow["jobs"][job]["steps"] if step.get("id") == "tests")


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize("job", ["unit", "unit-selected", "unit-rerun"])
def test_unit_legs_keep_the_worker_helper(job: str) -> None:
    command = _step(job)["run"]
    assert 'workers=$(python -m scripts.ci_cpu_quota)' in command
    assert '-n "$workers"' in command
    assert "-n auto" not in command


@pytest.mark.feature("pr-unit-workers-use-cpu-request")
@pytest.mark.parametrize("job", ["unit", "unit-selected", "unit-rerun"])
def test_pull_request_unit_legs_enable_the_request_limit(job: str) -> None:
    flag = _step(job)["env"].get("CI_CPU_REQUEST_LIMIT")
    if job == "unit-selected":
        assert flag == "1"
    else:
        assert flag == (
            "${{ (github.event_name == 'merge_group' || github.event_name == 'pull_request') "
            "&& '1' || '' }}"
        )
