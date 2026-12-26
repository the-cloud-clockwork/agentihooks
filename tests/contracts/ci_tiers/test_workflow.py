import json
import re
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.test_ci_hosted_lanes import _resolve

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[3]
DURATION_JOB = (
    "durations"
    if "durations" in yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    else "select"
)
UNIT = {DURATION_JOB, "split", "unit", "shard-check", "test-count", "collect", "gate-required"} | (
    {"test-summary"}
    if "test-summary" in yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    else set()
)
QUEUE = UNIT | {"queue-fail-fast", "lab-verdict", "lab-authority", "queue-order", "coverage-ratchet"}
PULL_REQUEST = (
    UNIT - {"split"}
    | {
        "select",
        "lint",
        "lint-actions",
        "semgrep",
        "sonar",
        "sonar-prepare",
        "mutation-plan",
        "mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "mutation-shard",
        "mutation",
        "writer-lock",
        "lab-verdict",
        "lab-authority",
    }
    | ({"docs"} if "docs" in yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"] else set())
)
SELECTED = PULL_REQUEST - {"unit", "shard-check"} | {"unit-selected"}
MUTATION = {name for name in PULL_REQUEST if name.startswith("mutation")} | {"mutation-stats-seed"}
PROMOTION = (PULL_REQUEST - {"sonar-prepare"} - MUTATION) | {
    "split",
    "admission",
    "type-gate",
    "install-smoke",
    "queue-fail-fast",
    "reuse",
    "coverage-ratchet",
    "coverage-baseline",
    "dep-manifest",
    "sonar-after-unit",
    "promote",
    "promotion-ready",
    "refresh-durations",
    "mutation-start",
    "flake-budget",
    "swarm-image",
    "worker-image",
    "brain-smoke",
    "writer-lock",
    "ledger-load",
    "ledger-equivalence",
    "hierarchy-cpu",
    "tick-scale",
    "tick-pattern-tree",
    "type-gate-tree",
    "kind-due",
    "helm-kind",
    "stage-budget",
}


def enabled(
    condition: str | bool,
    event: str,
    needs: dict[str, SimpleNamespace],
    base_ref: str = "dev",
    ref: str = "refs/heads/dev",
) -> bool:
    if isinstance(condition, bool):
        return condition
    expression = condition.removeprefix("${{").removesuffix("}}").strip()
    expression = expression.replace("&&", " and ").replace("||", " or ").replace("!cancelled()", "not cancelled()")
    expression = expression.replace("!contains", "not contains").replace("needs.*.result", "results")
    expression = expression.replace("!(", "not (")
    expression = re.sub(r"needs\.([a-z]+(?:-[a-z]+)*)", r'needs["\1"]', expression)
    return bool(
        eval(
            expression,
            {"__builtins__": {}},
            {
                "github": SimpleNamespace(
                    event_name=event,
                    base_ref=base_ref,
                    ref=ref,
                    repository="the-cloud-clockwork/agentihooks",
                    event=SimpleNamespace(
                        pull_request=SimpleNamespace(
                            head=SimpleNamespace(repo=SimpleNamespace(full_name="the-cloud-clockwork/agentihooks"))
                        )
                    ),
                ),
                "contains": lambda values, value: value in values,
                "results": [need.result for need in needs.values()],
                "needs": needs,
                "always": lambda: True,
                "cancelled": lambda: False,
                "fromJSON": lambda text: defaultdict(lambda: None, json.loads(text)),
                "true": True,
            },
        )
    )


def jobs_for(
    event: str, base_ref: str = "dev", scope: str = "full", collected: str = "false", authoritative: str = ""
) -> set[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    completed = {}
    pending = dict(jobs)
    while pending:
        ready = False
        for name, job in list(pending.items()):
            dependencies = job.get("needs", [])
            if isinstance(dependencies, str):
                dependencies = [dependencies]
            if not set(dependencies) <= completed.keys():
                continue
            needs = {dependency: completed[dependency] for dependency in dependencies}
            condition = job.get("if", "")
            if "if" in job:
                runs = enabled(condition, event, needs, base_ref)
            else:
                runs = all(need.result == "success" for need in needs.values())
            completed[name] = SimpleNamespace(
                result="success" if runs else "skipped",
                outputs=SimpleNamespace(
                    due="true",
                    reused="false",
                    forwarded="false",
                    scope=scope if runs else "",
                    analysis="A1" if runs else "",
                    shards="[0, 1]",
                    stats_parts="[0, 1]",
                    sonar="run",
                    probe="true",
                    probe_shards="[0, 1]",
                    collected=collected,
                    authoritative=authoritative if runs else "",
                ),
            )
            del pending[name]
            ready = True
        assert ready, pending
    return {name for name, job in completed.items() if job.result == "success"}


def _planned_jobs(event: str) -> set[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    additions = {"pull_request": {"type-gate"}, "workflow_dispatch": {"feature-suite"}}
    return additions.get(event, set()) & jobs.keys()


@pytest.mark.parametrize(
    "event,expected", [("merge_group", QUEUE), ("pull_request", PULL_REQUEST), ("workflow_dispatch", PROMOTION)]
)
def test_each_event_runs_only_its_tier_jobs(event: str, expected: set[str]) -> None:
    expected = expected | _planned_jobs(event)
    assert jobs_for(event) == expected


def test_a_plan_that_collected_the_stats_skips_the_stats_and_refine_jobs() -> None:
    expected = (PULL_REQUEST | _planned_jobs("pull_request")) - {"mutation-stats", "mutation-refine"}
    assert jobs_for("pull_request", collected="true") == expected


@pytest.mark.parametrize("event", ["pull_request", "merge_group", "workflow_dispatch"])
def test_planned_jobs_keep_their_event_tiers(event: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = jobs_for(event)
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    jobs = workflow["jobs"]
    jobs["type-gate"] = {"if": "github.event_name == 'pull_request'", "runs-on": "ubuntu-latest"}
    jobs["gate-required"]["needs"].append("type-gate")
    jobs["feature-suite"] = {"if": "github.event_name == 'workflow_dispatch'", "runs-on": "ubuntu-latest"}
    for job_id in ("promotion-ready", "promote"):
        jobs[job_id]["needs"].append("feature-suite")
    path = tmp_path / ".github/workflows/test.yml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(workflow))
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    additions = {"pull_request": {"type-gate"}, "merge_group": set(), "workflow_dispatch": {"feature-suite"}}
    assert jobs_for(event) == (baseline - {"type-gate"}) | additions[event]


def test_planned_jobs_are_wired_to_their_required_consumers() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    consumers = {"type-gate": ("gate-required",), "feature-suite": ("promotion-ready", "promote")}
    for job_id, required in consumers.items():
        if job_id in jobs:
            for consumer in required:
                assert job_id in jobs[consumer]["needs"]


def test_selected_pull_requests_run_the_selected_leg_instead_of_the_shards() -> None:
    assert jobs_for("pull_request", scope="selected") == SELECTED | _planned_jobs("pull_request")


LAB_GATES = (
    "lint",
    "type-gate",
    "docs",
    "semgrep",
    "writer-lock",
    "test-count",
    "unit-selected",
    "unit",
    "shard-check",
    "sonar",
    "mutation",
)


@pytest.mark.parametrize("gate", LAB_GATES)
def test_an_authoritative_gate_skips_on_pull_requests_and_merge_groups(gate: str) -> None:
    held = json.dumps({gate: True})
    scope = "selected" if gate == "unit-selected" else "full"
    skipped = {gate} | ({"sonar-prepare"} if gate == "sonar" else set())
    assert jobs_for("pull_request", scope=scope, authoritative=held) == jobs_for("pull_request", scope=scope) - skipped
    assert gate in jobs_for("pull_request", scope=scope, authoritative=json.dumps({gate: False}))
    ratchet = {"coverage-ratchet"} if gate == "unit" else set()
    assert jobs_for("merge_group", authoritative=held) == jobs_for("merge_group") - {gate} - ratchet
    assert gate not in jobs_for("workflow_dispatch", authoritative=held)


def test_every_lab_gate_needs_the_quick_authority_job_and_reads_its_authority() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert "lab-verdict" in jobs["gate-required"]["needs"]
    for gate in LAB_GATES:
        assert "lab-authority" in jobs[gate]["needs"]
        assert jobs[gate]["if"].endswith(
            f" && fromJSON(needs.lab-authority.outputs.authoritative || '{{}}')['{gate}'] != true }}}}"
        )


def test_main_pull_requests_keep_their_nonmutation_checks() -> None:
    expected = PULL_REQUEST | _planned_jobs("pull_request")
    assert jobs_for("pull_request", "main") == expected - {
        "mutation-plan",
        "mutation-stats",
        "mutation-refine",
        "mutation-probe",
        "mutation-replan",
        "mutation-shard",
        "mutation",
    }


TAKEN = {"mutation": "gate-mutation", "mutation-stats": "gate-mutation-stats"}


def _beside() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The mutation jobs of the gate, those of Proofs under the names of the gate, and the whole Proofs workflow."""
    folder = ROOT / ".github/workflows"
    jobs = yaml.safe_load((folder / "test.yml").read_text())["jobs"]
    gate = {name: job for name, job in jobs.items() if name in MUTATION}
    text = (folder / "proofs.yml").read_text()
    renamed = yaml.safe_load(text.replace("needs.gate-mutation", "needs.mutation"))["jobs"]
    return gate, {name: renamed[TAKEN.get(name, name)] for name in gate}, yaml.safe_load(text)


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_the_mutation_run_repeats_the_mutation_jobs_of_the_gate_and_leaves_runners_free() -> None:
    gate, beside, _ = _beside()
    assert len(beside) == 8
    outside = {"needs", "if", "strategy"}
    for name, job in beside.items():
        assert {key: value for key, value in job.items() if key not in outside} == {
            key: value for key, value in gate[name].items() if key not in outside
        }
        needed = gate[name].get("needs", [])
        kept = {TAKEN.get(need, need) for need in ([needed] if isinstance(needed, str) else needed) if need in beside}
        assert set(job.get("needs", [])) == (set() if name == "mutation-stats-seed" else kept)
        strategy = {key: value for key, value in job.get("strategy", {}).items() if key != "max-parallel"}
        assert strategy.items() <= gate[name].get("strategy", {}).items()
    assert beside["mutation-shard"]["strategy"]["max-parallel"] == 8


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_the_mutation_run_never_holds_the_place_of_a_gate_and_starts_only_when_chosen() -> None:
    _, beside, proofs = _beside()
    assert proofs["concurrency"]["group"] == "${{ format('focused-proof-{0}', github.run_id) }}"
    assert not [name for name, job in beside.items() if "concurrency" in job]
    roots = {name: job["if"] for name, job in beside.items() if not job.get("needs")}
    assert roots == {
        "mutation-stats-seed": "${{ inputs.proof == 'mutation-gate' && github.ref == 'refs/heads/dev' }}",
        "mutation-plan": "${{ !cancelled() && inputs.proof == 'mutation-gate' }}",
    }
    assert all(
        "needs.mutation-plan.result == 'success'" in beside[name]["if"]
        for name in ("mutation-stats", "mutation-refine", "mutation-probe", "mutation-shard", "mutation")
    )
    assert proofs["run-name"] == (
        "${{ inputs.proof == 'mutation-gate' && "
        "format('Mutation of {0} since {1}', inputs.head || github.sha, inputs.base) || '' }}"
    )


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_a_gate_on_dev_runs_no_mutation_job_and_starts_their_run_after_a_green_grade() -> None:
    assert len(MUTATION) == 8
    assert not MUTATION & jobs_for("workflow_dispatch")
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    start = jobs["mutation-start"]
    assert set(start["needs"]) == {"admission", "gate-required", "promote"}
    for grade in ("success", "failure", "cancelled", "skipped"):
        for promoted in ("success", "failure", "skipped"):
            needs = {
                "admission": SimpleNamespace(result="success"),
                "gate-required": SimpleNamespace(result=grade),
                "promote": SimpleNamespace(result=promoted),
            }
            assert enabled(start["if"], "workflow_dispatch", needs) is (grade == "success")
            assert not enabled(start["if"], "workflow_dispatch", needs, ref="refs/heads/task")
            assert not enabled(start["if"], "pull_request", needs)
    assert not [name for name, job in jobs.items() if "mutation-start" in job.get("needs", [])]
    step = start["steps"][-1]
    assert (step["env"]["BASE"], step["env"]["HEAD"]) == ("${{ inputs.base }}", "${{ inputs.head || github.sha }}")
    assert step["run"].endswith('ci_gate_dispatch start-mutation --before "$BASE" --head "$HEAD"')


@pytest.mark.feature("mutation-run-beside-the-next-gate")
@pytest.mark.parametrize("collected", ["true", "false"])
@pytest.mark.parametrize("stats", ["success", "failure", "cancelled", "skipped"])
def test_the_closing_mutation_job_runs_and_says_not_graded_when_the_statistics_did_not_end(
    stats: str, collected: str
) -> None:
    _, beside, _ = _beside()
    closing = beside["mutation"]
    outputs = SimpleNamespace(shards="[0, 1]", stats_parts="[0, 1]", collected=collected, forwarded="false")
    needs = {
        "mutation-plan": SimpleNamespace(result="success", outputs=outputs),
        "mutation-stats": SimpleNamespace(result=stats),
        "mutation-shard": SimpleNamespace(result="skipped"),
    }
    assert enabled(closing["if"], "workflow_dispatch", needs)
    last = closing["steps"][-1]
    assert enabled(last["if"], "workflow_dispatch", needs)
    assert last["env"]["STATS"] == "${{ needs.mutation-stats.result }}"
    assert "::error::Not graded:" in last["run"]
    assert last["run"].rstrip().endswith("exit 1")


def test_the_retired_queue_baseline_leaves_the_workflow_and_the_gate_takes_the_promotion_form() -> None:
    from scripts import ci_reuse, gate_protected

    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert "queue-baseline" not in jobs
    assert not any("queue-baseline" in job.get("needs", []) for job in jobs.values())
    options = {"consolidated": True} if DURATION_JOB == "select" else {}
    steps: Any = gate_protected._mutation_read(gate_protected._without_lab_refresh(jobs["gate-required"]["steps"]))
    if "sonar-prepare" in jobs["gate-required"]["needs"]:
        steps = ci_reuse.sonar_preparation(steps, reverse=True)
        assert steps is not None
    assert "type-gate" in jobs["gate-required"]["needs"]
    steps[0]["run"] = steps[0]["run"].replace('"docs", "semgrep"', '"semgrep"')
    assert steps in [
        ci_reuse.queue_ratchet_required(
            ci_reuse.split_required(
                ci_reuse.typing_required(
                    ci_reuse.test_only_sonar(
                        ci_reuse.selection_diagnostic(
                            forward(
                                finish(
                                    rerun(
                                        ci_reuse.inline_mutation(
                                            ci_reuse.postgres_required(
                                                lab(
                                                    ci_reuse.gate_steps(
                                                        queue_tier=True,
                                                        promotion=True,
                                                        **options,
                                                        summary=summary,
                                                        watcher_loss=True,
                                                    )
                                                )
                                            )
                                        )
                                    )
                                )
                            )
                        )
                    )
                )
            )
        )
        for forward in (list, ci_reuse.forwarded_stats, ci_reuse.collected_stats)
        for summary in (False, True)
        for rerun in (list, ci_reuse.lost_rerun)
        for finish in (list, ci_reuse.pipefail_summary)
        for lab in (list, ci_reuse.lab_verdict, ci_reuse.queue_lab_verdict, ci_reuse.gate_lab_verdict)
    ]


def test_the_queue_gate_needs_the_fail_fast_watcher():
    from scripts.ci_queue_fail_fast import SELF

    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert SELF in jobs, f"the Tests workflow has no {SELF} job"
    assert SELF in jobs["gate-required"]["needs"], f"the required gate does not need {SELF}"


def test_the_queue_keeps_completeness_but_skips_the_shard_time_budget():
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["shard-check"]
    completeness = next(
        step for step in job["steps"] if step.get("name") == "Check every collected test ran in exactly one shard"
    )
    budget = next(step for step in job["steps"] if "tests.shard_budget" in step.get("run", ""))
    assert "merge_group" not in completeness.get("if", "")
    assert enabled(budget.get("if", True), "merge_group", {}) is False
    assert enabled(budget.get("if", True), "pull_request", {}) is True


def test_the_shard_time_budget_grades_pull_requests_and_reports_on_promotion():
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["shard-check"]
    budget = next(step for step in job["steps"] if "tests.shard_budget" in step.get("run", ""))
    flag = budget["env"]["REPORT"]
    assert _resolve({"group": flag}, event_name="workflow_dispatch", ref="refs/heads/dev")["group"] == "--report"
    assert _resolve({"group": flag}, event_name="pull_request")["group"] == ""
    assert re.fullmatch(
        r"python3? -m tests\.shard_budget \$REPORT (shard-durations/\*|shard-reports/durations-\*)/durations\.json",
        budget["run"],
    )


def _concurrency(
    event: str, run_id: int, number: int | None = None, actor: str = "tcc-main-ci[bot]", attempt: int = 1
) -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    return _resolve(
        workflow["concurrency"],
        event_name=event,
        ref="refs/heads/dev",
        run_id=run_id,
        actor=actor,
        run_attempt=attempt,
        event={"pull_request": {"number": number}},
    )


def test_gate_runs_share_one_group_without_cancelling_the_running_one() -> None:
    expected = {"group": "promotion-dev", "queue": "single", "cancel-in-progress": False}
    assert all(_concurrency("workflow_dispatch", run_id) == expected for run_id in (1000, 1061, 1004, 1009))


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
@pytest.mark.parametrize(
    ("actor", "attempt", "group", "queue"),
    [
        ("agenticore-app[bot]", 1, "gate-by-hand-1000", "single"),
        ("nestorcolt", 2, "gate-by-hand-1000", "max"),
        ("tcc-main-ci[bot]", 2, "promotion-dev", "max"),
    ],
    ids=["started-by-hand", "started-and-rerun-by-hand", "gate-of-ci-rerun"],
)
def test_a_gate_started_or_rerun_by_hand_replaces_no_waiting_gate(
    actor: str, attempt: int, group: str, queue: str
) -> None:
    found = _concurrency("workflow_dispatch", 1000, actor=actor, attempt=attempt)
    assert found == {"group": group, "queue": queue, "cancel-in-progress": False}


@pytest.mark.parametrize("event,number", [("merge_group", None), ("pull_request", 7)])
def test_queue_and_pull_request_runs_keep_their_own_groups(event, number):
    first, second = _concurrency(event, 1000, number), _concurrency(event, 1061, number + 1 if number else None)
    assert first["group"] != second["group"]
    assert "promotion" not in first["group"]
    assert first["cancel-in-progress"] is (event == "pull_request")
