"""Each Tests stage's wall time, from its first job's creation to its last job's end, against its budget.

A stage's budget includes runner pickup, and the budgets along the longest chain of needs keep a pull request run
under fifteen minutes from push to Gate Required. A mutation plan job that took the collected path, collecting the
mutation stats and refining or mutating in the job, does the stats and refine jobs' work, so it is held to its
collected budget instead.
"""

from datetime import datetime
from typing import Any

RUN_BUDGET_S = 15 * 60
GATE = "Gate — Required"
SELF = "stage-budget"
# Spans the whole merge queue run by design, so its wall time is not a stage's.
WATCHER = "queue-fail-fast"
BUDGETS = {
    "type-gate": 300,
    "type-gate-tree": 600,
    "promote": 10 * 60,
    "admission": 30,
    "reuse": 30,
    "split": 240,
    "select": 120,
    "lab-authority": 60,
    "lab-verdict": 60,
    "unit": 300,
    # Merge queue only, after a lost runner; stage budgets grade push and dispatch runs.
    "unit-lost": 0,
    "unit-rerun": 0,
    "unit-selected": 300,
    "shard-check": 90,
    "test-count": 120,
    "collect": 120,
    "lint": 240,
    "lint-actions": 240,
    "docs": 120,
    "sonar": 240,
    "sonar-prepare": 120,
    "sonar-after-unit": 570,
    "dep-manifest": 120,
    "coverage-ratchet": 90,
    "queue-fail-fast": 60,
    "mutation-plan": 60,
    "mutation-stats": 210,
    "mutation-start": 60,
    "mutation-stats-seed": 300,
    "mutation-refine": 60,
    "mutation-probe": 120,
    "mutation-replan": 30,
    "mutation-shard": 210,
    "mutation": 60,
    "worker-image": 300,
    "swarm-image": 180,
    "semgrep": 120,
    "ledger-load": 240,
    "ledger-equivalence": 480,
    "feature-suite": 180,
    "hierarchy-cpu": 15 * 60,
    "tick-scale": 30 * 60,
    "tick-pattern-tree": 120,
    "brain-smoke": 90,
    "writer-lock": 180,
    "install-smoke": 180,
    "kind-due": 60,
    "helm-kind": 480,
    "gate-required": 60,
    "promotion-ready": 60,
    "test-summary": 60,
    "refresh-durations": 120,
    "coverage-baseline": 120,
    "flake-budget": 120,
    "stage-budget": 60,
}
COLLECTED_BUDGETS = {"mutation-plan": 330}
COLLECTED_STEP = "Take the local actions from the workflow revision for the stats"


def seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def stage_of(name: str) -> str:
    return {GATE: "gate-required", "Queue gate summary": "test-summary"}.get(name, name.split(" / ")[0].split(" (")[0])


def stages(jobs: list[dict]) -> dict[str, float]:
    spans: dict[str, tuple[float, float]] = {}
    queue_pair = any(job["name"] == "Queue gate summary" for job in jobs)
    for job in jobs:
        stage = stage_of(job["name"])
        if (
            stage == WATCHER
            or (queue_pair and job["name"] == GATE)
            or job.get("conclusion") == "skipped"
            or not job.get("completed_at")
        ):
            continue
        begin, end = seconds(job["created_at"]), seconds(job["completed_at"])
        first, last = spans.get(stage, (begin, end))
        spans[stage] = (min(first, begin), max(last, end))
    return {stage: end - begin for stage, (begin, end) in spans.items()}


def budget(stage: str, jobs: list[dict[str, Any]]) -> int | None:
    collected = stage in COLLECTED_BUDGETS and any(
        stage_of(job["name"]) == stage and step["name"] == COLLECTED_STEP and step["conclusion"] != "skipped"
        for job in jobs
        for step in job.get("steps", ())
    )
    return COLLECTED_BUDGETS[stage] if collected else BUDGETS.get(stage)


def report(run: dict[str, Any], jobs: list[dict[str, Any]], end_s: float) -> dict[str, Any]:
    rows = [
        {
            "stage": stage,
            "seconds": round(spent),
            "budget": budget(
                "sonar-after-unit"
                if stage == "sonar" and run.get("event") == "workflow_dispatch" and run.get("head_branch") == "dev"
                else stage,
                jobs,
            ),
        }
        for stage, spent in sorted(stages(jobs).items(), key=lambda item: (-item[1], item[0]))
    ]
    return {"total": round(end_s - seconds(run["run_started_at"])), "stages": rows}


def over(row: dict) -> bool:
    return row["budget"] is None or row["seconds"] > row["budget"]


def clock(spent: int) -> str:
    return f"{spent // 60}m{spent % 60:02d}s"


def verdict(row: dict) -> str:
    if row["budget"] is None:
        return "no budget"
    return "over" if over(row) else "ok"


def budget_cell(row: dict) -> str:
    return "none" if row["budget"] is None else clock(row["budget"])


def run_state(total: int) -> str:
    return "over" if total > RUN_BUDGET_S else "ok"


def render(result: dict) -> list[str]:
    lines = [f"{'stage':<20} {'wall':>7} {'budget':>7}  verdict"]
    for row in result["stages"]:
        lines.append(f"{row['stage']:<20} {clock(row['seconds']):>7} {budget_cell(row):>7}  {verdict(row)}")
    total = result["total"]
    lines.append(f"{'push to this report':<20} {clock(total):>7} {clock(RUN_BUDGET_S):>7}  {run_state(total)}")
    return lines
