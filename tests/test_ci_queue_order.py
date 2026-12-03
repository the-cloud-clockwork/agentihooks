from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.feature("queue-head-runner-admission")
ROOT = Path(__file__).resolve().parents[1]


def test_later_queue_demand_requires_head_admission() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert "queue-order" in jobs, "Later groups can request queue runners before the head's shards start"
    admission = jobs["queue-order"]
    assert admission["if"] == "github.event_name == 'merge_group'"
    assert "anton-oss-light" in admission["runs-on"]
    assert "anton-oss-queue" not in admission["runs-on"]
    assert admission["permissions"]["actions"] == "read"
    for name in ("collect", "test-count", "split", "unit"):
        assert "queue-order" in jobs[name]["needs"], name
        assert "github.event_name != 'merge_group' || needs.queue-order.result == 'success'" in jobs[name]["if"], name
    assert jobs["collect"]["needs"] == jobs["select"]["needs"]
    assert "needs.select" not in jobs["collect"]["if"]
