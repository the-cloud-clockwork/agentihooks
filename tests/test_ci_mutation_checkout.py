import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.contracts.ci_tiers.test_workflow import enabled
from tests.test_redis_double_gate import LIST

pytestmark = pytest.mark.unit
_ROOT = Path(__file__).resolve().parents[1]
FETCHING = ("mutation-plan", "mutation-stats", "mutation-probe", "mutation-shard", "mutation")
JOBS = ("mutation-stats-seed", *FETCHING)
LIGHT = ("mutation-plan", "mutation-stats")
LOCAL_DEV = "git update-ref refs/remotes/origin/dev HEAD"
DEV_GATE_FILTER = (
    "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && 'blob:none' || '' }}"
)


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
    checkouts = [step["with"] for step in _steps(job) if step.get("uses", "").startswith("actions/checkout")]
    assert len(checkouts) == (2 if job in LIGHT else 1)
    for checkout in checkouts:
        assert set(checkout) - {"filter"} == {"ref", "fetch-depth"}
        depth = str(checkout["fetch-depth"])
        assert depth.endswith("&& 2147483647 || 0 }}")
        events = ("push", "pull_request", "merge_group", "workflow_dispatch")
        assert [event for event in events if enabled(depth, event, {})] == ["workflow_dispatch"]
        assert not enabled(depth, "workflow_dispatch", {}, ref="refs/heads/feature")


@pytest.mark.feature("mutation-plan-leaves-out-old-file-contents")
def test_only_the_plan_and_the_statistics_parts_leave_old_file_contents_out_and_only_on_a_dev_gate() -> None:
    filters = {
        job: [step["with"].get("filter") for step in _steps(job) if step.get("uses", "").startswith("actions/checkout")]
        for job in JOBS
    }
    for job in LIGHT:
        assert filters.pop(job) == [DEV_GATE_FILTER, DEV_GATE_FILTER]
    assert {found for job in filters.values() for found in job} == {None}


@pytest.mark.feature("mutation-plan-reads-the-kept-coverage-record")
def test_the_plan_of_a_dev_gate_restores_the_coverage_record_the_dev_pushes_keep_and_names_its_folder() -> None:
    steps = _steps("mutation-plan")
    [restore] = [step for step in steps if step.get("with", {}).get("path") == "~/dep-records"]
    [plan] = [step for step in steps if step.get("id") == "plan"]
    selector = yaml.safe_load((_ROOT / ".github/jobs/dev-push/select/action.yml").read_text())["runs"]["steps"]
    [saved] = [step for step in selector if step.get("uses", "").startswith("actions/cache/save@")]
    assert restore["with"]["path"] == saved["with"]["path"]
    assert restore["uses"].startswith("actions/cache/restore@")
    assert restore["with"]["restore-keys"] == "dep-records-"
    assert [enabled(restore["if"], event, {}) for event in ("pull_request", "workflow_dispatch")] == [False, True]
    assert not enabled(restore["if"], "workflow_dispatch", {}, ref="refs/heads/feature")
    assert plan["run"].startswith('DEP_RECORDS="$HOME/dep-records" python ')
    assert steps.index(restore) < steps.index(plan)


@pytest.mark.feature("mutation-plan-leaves-out-old-file-contents")
def test_a_plan_that_runs_tests_fetches_the_old_file_contents_their_workspace_cannot_fetch() -> None:
    steps = _steps("mutation-plan")
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch the old file contents the test workspaces read")]
    assert fetch["run"] == 'git fetch --no-tags --refetch --no-filter origin "$(git rev-parse HEAD)"'
    condition = fetch["if"]
    collecting = "steps.collect.outputs.collected == 'true'"
    assert condition.startswith(f"{collecting} && ")
    dev_gate = condition.removeprefix(f"{collecting} && ")
    assert [enabled(dev_gate, event, {}) for event in ("pull_request", "workflow_dispatch")] == [False, True]
    decided = next(index for index, step in enumerate(steps) if step.get("id") == "collect")
    assert decided < steps.index(fetch) < names.index("Collect every stats part as a parallel process")


@pytest.mark.feature("mutation-stats-leave-out-old-file-contents")
def test_a_statistics_part_fetches_the_old_list_a_test_reads_before_it_runs_tests(tmp_path: Path) -> None:
    steps = _steps("mutation-stats")
    names = [step.get("name") for step in steps]
    fetch = steps[names.index("Fetch the old list a test reads")]
    collect = next(index for index, step in enumerate(steps) if "--stats-part" in step.get("run", ""))
    assert steps.index(fetch) < collect
    dev_gate = fetch["if"].removesuffix(" && needs.mutation-plan.outputs.forwarded != 'true'")
    assert [enabled(dev_gate, event, {}) for event in ("pull_request", "workflow_dispatch")] == [False, True]
    assert not enabled(dev_gate, "workflow_dispatch", {}, ref="refs/heads/feature")

    def git(folder: Path, *command: str) -> str:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        return subprocess.run(
            ["git", *identity, *command], cwd=folder, check=True, capture_output=True, text=True
        ).stdout

    source = tmp_path / "source"
    (source / "tests").mkdir(parents=True)
    git(source, "init", "--quiet")
    git(source, "config", "uploadpack.allowFilter", "true")
    git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
    for text in ("old\n", "new\n"):
        (source / LIST).write_text(text)
        git(source, "add", ".")
        git(source, "commit", "--quiet", "-m", text)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", "--filter=blob:none", source.as_uri(), str(clone))
    borrowed = tmp_path / "borrowed"
    borrowed.mkdir()
    git(borrowed, "init", "--quiet")
    (borrowed / ".git/objects/info/alternates").write_text(f"{clone / '.git/objects'}\n")
    old = f"{git(clone, 'rev-parse', 'HEAD~1').strip()}:{LIST}"
    with pytest.raises(subprocess.CalledProcessError):
        git(borrowed, "show", old)
    subprocess.run(["bash", "-euc", fetch["run"]], cwd=clone, check=True)
    assert git(borrowed, "show", old) == "old\n"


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
    assert (forwarded in condition) == (job == "mutation-stats" or steps[checkout].get("if") == forwarded)
    dev_gate = condition.removesuffix(f" && {forwarded}")
    assert [enabled(dev_gate, event, {}) for event in ("pull_request", "workflow_dispatch")] == [False, True]
    assert not enabled(dev_gate, "workflow_dispatch", {}, ref="refs/heads/feature")
