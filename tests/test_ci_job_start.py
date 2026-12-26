import json
import re
from pathlib import Path

import pytest

from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent

_ORDER_EDGE_REASONS = {
    ("*", "admission"): "A full Tests dispatch runs only once admission sees gate plant intent.",
    ("*", "queue-order"): "Queue runners start after the previous group allocated its shards.",
    ("select", "reuse"): "The protected grader pins the needs of the durations provenance job.",
    ("sonar", "unit"): "Sonar reads each leg's coverage artifact through coverage/arrivals.py.",
    ("sonar", "unit-selected"): "Sonar reads each leg's coverage artifact through coverage/arrivals.py.",
    ("sonar-after-unit", "unit"): "Beside the legs it held a runner they queued for (run 45890810721).",
    ("queue-fail-fast", "shard-check"): "The queue verifier reads the shard-check result via the jobs API.",
    ("coverage-baseline", "coverage-ratchet"): "A baseline is published only from a passed ratchet.",
    ("mutation-start", "gate-required"): "Only a green grade starts the mutation run.",
    ("mutation-start", "promote"): "The mutation run takes no runner before the promotion ended.",
    ("mutation-stats-seed", "mutation-plan"): "The seed runs only beside a plan, which a gate on dev leaves to Proofs.",
}


def _job_steps(job: dict) -> list[dict]:
    if str(job.get("uses", "")).startswith("./"):
        called = load_yaml(_ROOT / job["uses"])
        return [step for called_job in called["jobs"].values() for step in called_job.get("steps") or []]
    return job.get("steps") or []


def _artifact_globs(job: dict, action: str) -> set[str]:
    globs: set[str] = set()
    for step in _job_steps(job):
        given = step.get("with") or {}
        if action not in str(step.get("uses", "")) or given.get("run-id"):
            continue
        for key in ("name", "pattern"):
            for line in re.sub(r"\$\{\{.*?\}\}", "*", str(given.get(key) or "")).split():
                braces = re.fullmatch(r"(.*)\{([^{}]*)\}(.*)", line)
                globs |= {braces[1] + part + braces[3] for part in braces[2].split(",")} if braces else {line}
    return globs


def _globs_overlap(left: str, right: str) -> bool:
    heads = left.split("*")[0], right.split("*")[0]
    tails = left.split("*")[-1], right.split("*")[-1]
    return (
        (heads[0].startswith(heads[1]) or heads[1].startswith(heads[0]))
        and (tails[0].endswith(tails[1]) or tails[1].endswith(tails[0]))
        and ("*" in left or "*" in right or left == right)
    )


def _carries_data(jobs: dict, name: str, needed: str) -> bool:
    text = json.dumps(jobs[name])
    reads = re.search(rf"needs\.{re.escape(needed)}(?![\w-])(?!\.result)", text) is not None
    whole = "toJSON(needs)" in text or "needs.*" in text or ("GITHUB_RUN_ID" in text and "/jobs" in text)
    uploads = _artifact_globs(jobs[needed], "upload")
    artifacts = any(_globs_overlap(d, u) for d in _artifact_globs(jobs[name], "download") for u in uploads)
    return reads or whole or artifacts


def _needs(job: dict) -> list[str]:
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else list(needs)


def _reached(kept: set[tuple[str, str]], name: str) -> set[str]:
    seen: set[str] = set()
    frontier = [name]
    while frontier:
        current = frontier.pop()
        for job, needed in kept:
            if job == current and needed not in seen:
                seen.add(needed)
                frontier.append(needed)
    return seen


def _blocking_order_edges(jobs: dict) -> set[tuple[str, str]]:
    edges = {(name, needed) for name, job in jobs.items() for needed in _needs(job)}
    kept = {
        edge
        for edge in edges
        if _carries_data(jobs, *edge) or edge in _ORDER_EDGE_REASONS or ("*", edge[1]) in _ORDER_EDGE_REASONS
    }
    return {edge for edge in edges - kept if edge[1] not in _reached(kept, edge[0])}


@pytest.mark.feature("test-jobs-start-together")
def test_no_test_job_waits_on_a_job_whose_data_it_does_not_read() -> None:
    jobs = load_yaml(_ROOT / ".github/workflows/test.yml")["jobs"]
    assert _blocking_order_edges(jobs) == set()
    jobs["lint"]["needs"].append("unit")
    jobs["refresh-durations"]["needs"].append("shard-check")
    assert _blocking_order_edges(jobs) == {("lint", "unit"), ("refresh-durations", "shard-check")}


_PINNED_EDGES = {
    ("queue-fail-fast", "select"): "The protected grader pins the queue verifier's exact needs list.",
    ("mutation", "mutation-probe"): "The protected grader admits mutation-probe only while mutation needs it.",
}


def _reads(jobs: dict, name: str, needed: str) -> bool:
    named = re.search(rf"needs\.{re.escape(needed)}(?![\w-])", json.dumps(jobs[name])) is not None
    return named or _carries_data(jobs, name, needed)


def _redundant_edges(jobs: dict) -> set[tuple[str, str]]:
    edges = {(name, needed) for name, job in jobs.items() for needed in _needs(job)}
    return {edge for edge in edges if not _reads(jobs, *edge) and edge[1] in _reached(edges - {edge}, edge[0])}


@pytest.mark.feature("test-jobs-list-only-needs-they-read")
def test_no_test_job_lists_a_need_it_neither_reads_nor_first_reaches() -> None:
    jobs = load_yaml(_ROOT / ".github/workflows/test.yml")["jobs"]
    assert _redundant_edges(jobs) == set(_PINNED_EDGES), (
        "A Tests job lists a need it never reads and already reaches through another need: "
        "drop it, or add it to _PINNED_EDGES with its reason."
    )
    jobs["unit"]["needs"].insert(0, "reuse")
    jobs["sonar"]["needs"].append("collect")
    assert _redundant_edges(jobs) == set(_PINNED_EDGES) | {("unit", "reuse"), ("sonar", "collect")}
