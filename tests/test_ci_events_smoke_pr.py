import ast
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "tests/events_smoke/test_launch_path.py"
SEAMS = {
    "test_a_pull_request_task_is_admitted_well_under_the_hive_wait_with_no_live_github_listing",
    "test_the_admitted_agent_record_carries_the_harness_account_model_and_effort_the_hive_launched",
    "test_a_claimed_task_with_no_live_agent_is_reopened_by_the_tick_on_the_events_engine",
    "test_a_hive_at_its_max_agents_takes_no_admission_and_a_hive_below_it_takes_the_offer",
    "test_no_legacy_launch_path_runs_while_the_spoke_launches_the_work",
    "test_the_hub_stops_a_seated_execution_and_its_hive_reaps_it_and_publishes_the_exit",
    "test_a_hub_admitted_agent_bound_to_another_account_is_retired_stopped_on_its_hive_and_refunded",
    "test_a_hub_admitted_agent_idle_for_the_kill_time_is_retired_stopped_on_its_hive_and_refunded",
}


def workflow(name: str) -> dict[Any, Any]:
    """Load one workflow file."""
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())


@pytest.mark.feature("events-smoke-pull-request-tier")
def test_the_events_smoke_runs_every_seam_on_a_real_nats_server_alone() -> None:
    called = workflow("events-smoke")
    assert "workflow_call" in called[True]
    job = called["jobs"]["smoke"]
    assert "services" not in job
    assert job["env"] == {"AGENTIHOOKS_EVENTS_SMOKE": "1"}
    steps = job["steps"]
    assert any(step.get("uses") == "./.github/actions/nats-server" for step in steps)
    [run] = [step for step in steps if "tests/events_smoke" in step.get("run", "")]
    assert "if" not in run and "continue-on-error" not in run and "|| true" not in run["run"]
    assert "--confcutdir=tests/events_smoke" in run["run"]
    module = ast.parse(SMOKE.read_text())
    found = {node.name for node in module.body if isinstance(node, ast.FunctionDef) and node.name.startswith("test")}
    assert found == SEAMS
    assert f"grep -q ' {len(SEAMS)} passed'" in run["run"]
