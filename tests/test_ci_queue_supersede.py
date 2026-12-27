from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


def _workflow() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())


def test_the_workflow_concurrency_stays_unchanged():
    concurrency = _workflow()["concurrency"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    assert concurrency["queue"] == (
        "${{ github.event_name == 'workflow_dispatch' && "
        "(github.ref != 'refs/heads/dev' || github.triggering_actor != 'tcc-main-ci[bot]') && 'max' || 'single' }}"
    )
    assert concurrency["group"].endswith(
        "|| format('tests-{0}-{1}', github.event_name, github.event.pull_request.number || github.run_id) }}"
    )
