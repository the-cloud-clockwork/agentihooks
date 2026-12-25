from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.contracts.ci_tiers.test_workflow import enabled

pytestmark = pytest.mark.unit
_ROOT = Path(__file__).resolve().parents[1]
FETCHING = ("mutation-plan", "mutation-stats", "mutation-probe", "mutation-shard", "mutation")
JOBS = ("mutation-stats-seed", *FETCHING)
LOCAL_DEV = "git update-ref refs/remotes/origin/dev HEAD"


def _steps(job: str) -> list[dict[str, Any]]:
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"][job]["steps"]


@pytest.mark.feature("mutation-dev-gate-fetches-graded-history")
def test_every_mutation_job_with_more_than_a_fixed_depth_is_held_to_the_light_checkout() -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    held, fetching = set(), set()
    for name in (name for name in jobs if name.startswith("mutation")):
        depths = [step["with"].get("fetch-depth", 1) for step in _steps(name) if "checkout@" in step.get("uses", "")]
        if any(depth not in (1, 2147483647) for depth in depths):
            held.add(name)
            fetching |= {name for step in _steps(name) if "git fetch" in step.get("run", "")}
    assert (held, fetching) == (set(JOBS), set(FETCHING))


@pytest.mark.feature("mutation-dev-gate-fetches-graded-history")
@pytest.mark.parametrize("job", JOBS)
def test_a_mutation_job_of_a_dev_gate_fetches_only_the_history_of_the_graded_commit(job: str) -> None:
    [checkout] = [step["with"] for step in _steps(job) if step.get("uses", "").startswith("actions/checkout")]
    assert set(checkout) == {"ref", "fetch-depth"}
    depth = str(checkout["fetch-depth"])
    assert depth.endswith("&& 2147483647 || 0 }}")
    events = ("push", "pull_request", "merge_group", "workflow_dispatch")
    assert [event for event in events if enabled(depth, event, {})] == ["workflow_dispatch"]
    assert not enabled(depth, "workflow_dispatch", {}, ref="refs/heads/feature")


@pytest.mark.feature("mutation-dev-gate-fetches-graded-history")
@pytest.mark.parametrize("job", FETCHING)
def test_a_dev_gate_names_the_graded_commit_as_dev_before_the_first_fetch(job: str) -> None:
    steps = _steps(job)
    [named] = [index for index, step in enumerate(steps) if step.get("run") == LOCAL_DEV]
    fetches = [index for index, step in enumerate(steps) if "git fetch" in step.get("run", "")]
    checkout = next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("actions/checkout"))
    assert checkout < named < fetches[0]
    forwarded = "needs.mutation-plan.outputs.forwarded != 'true'"
    condition = steps[named]["if"]
    assert (forwarded in condition) == (steps[checkout].get("if") == forwarded)
    dev_gate = condition.removesuffix(f" && {forwarded}")
    assert [enabled(dev_gate, event, {}) for event in ("pull_request", "workflow_dispatch")] == [False, True]
    assert not enabled(dev_gate, "workflow_dispatch", {}, ref="refs/heads/feature")
