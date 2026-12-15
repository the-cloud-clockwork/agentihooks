import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_gate_queue
from tests.ci_lab.gate_required_cases import load
from tests.test_ci_gate_queue import complete

pytestmark = pytest.mark.unit

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/test.yml"
SHARDS = [2, 7]
GATES = ["test-count", "shard-check", "unit"]
RAN = {
    "test-count": {"test-count"},
    "shard-check": {"shard-check (3.12)"},
    "unit": {"unit (3.12, 2)", "unit (3.12, 7)"},
}
SKIPPED_AS = {
    "test-count": "test-count",
    "shard-check": "shard-check",
    "unit": "unit (${{ matrix.python-version }}, ${{ matrix.shard }})",
}


def listing(*graded: str) -> list[dict[str, Any]]:
    """Return a passing merge group job listing whose graded gates GitHub skipped, under the names it lists them by."""
    ran: set[str] = set().union(*(RAN[gate] for gate in graded))
    jobs: list[dict[str, Any]] = [job for job in complete() if job["name"] not in ran]
    return jobs + [
        {"id": 900 + index, "name": SKIPPED_AS[gate], "status": "completed", "conclusion": "skipped"}
        for index, gate in enumerate(graded)
    ]


def verdict(results: dict[str, str], result: str = "success", authoritative: str | None = None) -> dict[str, Any]:
    """Return the lab verdict job as toJSON(needs.lab-verdict) renders it, holding every gate of results by default."""
    held = json.dumps({gate: True for gate in results}) if authoritative is None else authoritative
    return {
        "result": result,
        "outputs": {"authoritative": held} | {f"lab_{gate}": value for gate, value in results.items()},
    }


def without(jobs: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [job for job in jobs if job["name"] != name]


def summary_passes(graded: tuple[str, ...], lab: dict[str, Any]) -> bool:
    """Run the repository's merge group summary step on the recorded passing merge group with the graded gates
    skipped and the lab verdict job replaced."""
    base = load()["bases"]["merge_group"]
    needs: dict[str, Any] = json.loads(json.dumps(base["needs"]))
    needs["coverage-ratchet"] = {**needs["coverage-ratchet"], "result": "success"}
    for gate in graded:
        needs[gate] = {**needs[gate], "result": "skipped"}
    needs["lab-verdict"] = lab
    jobs: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    [step] = [step for step in jobs["gate-required"]["steps"] if step.get("name") == "Require every gate to succeed"]
    flags: dict[str, str] = base["flags"]
    environment = {
        "PATH": os.environ["PATH"],
        "NEEDS": json.dumps(needs),
        "EVENT": "merge_group",
        "MUTATION": flags["mutation"],
        "INLINE": flags["inline"],
        "KIND": flags["kind"],
        "REUSED": flags["reused"],
    }
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]]
    return subprocess.run(shell, env=environment, capture_output=True, text=True).returncode == 0


def verifier_passes(graded: tuple[str, ...], lab: dict[str, Any]) -> bool:
    try:
        return ci_gate_queue.verify(listing(*graded), SHARDS, lab=lab)
    except ValueError:
        return False


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("gate", GATES)
def test_a_skipped_queue_gate_is_refused_without_a_lab_verdict(gate: str) -> None:
    with pytest.raises(ValueError) as failure:
        ci_gate_queue.verify(listing(gate), SHARDS)
    assert gate in str(failure.value)


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_a_lab_verdict_row_in_the_job_listing_never_decides_the_queue(conclusion: str) -> None:
    jobs = complete() + [{"id": 800, "name": "lab-verdict", "status": "completed", "conclusion": conclusion}]
    assert ci_gate_queue.verify(jobs, SHARDS)


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize(
    "graded", [("test-count",), ("shard-check",), ("unit",), ("unit", "shard-check"), tuple(GATES)]
)
def test_a_listed_gate_passes_skipped_on_its_successful_lab_verdict(graded: tuple[str, ...]) -> None:
    assert ci_gate_queue.verify(listing(*graded), SHARDS, lab=verdict(dict.fromkeys(graded, "success")))


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("result", ["failure", "skipped", "cancelled", "neutral"])
@pytest.mark.parametrize("gate", GATES)
def test_a_listed_gate_whose_lab_verdict_did_not_pass_is_refused(gate: str, result: str) -> None:
    with pytest.raises(ValueError, match=f"Lab verdict did not pass: {gate}"):
        ci_gate_queue.verify(listing(gate), SHARDS, lab=verdict({gate: result}))


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("gate", GATES)
def test_a_listed_gate_without_a_lab_result_or_held_false_keeps_its_actions_rule(gate: str) -> None:
    for lab in (verdict({gate: ""}), verdict({gate: "success"}, authoritative=json.dumps({gate: False}))):
        with pytest.raises(ValueError):
            ci_gate_queue.verify(listing(gate), SHARDS, lab=lab)
        assert ci_gate_queue.verify(complete(), SHARDS, lab=lab)


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("gate", GATES)
def test_a_listed_gate_that_ran_in_actions_is_refused(gate: str) -> None:
    with pytest.raises(ValueError):
        ci_gate_queue.verify(complete(), SHARDS, lab=verdict({gate: "success"}))


@pytest.mark.feature("queue-lab-authority")
def test_unlisted_queue_gates_keep_their_actions_rule() -> None:
    with pytest.raises(ValueError, match="Unexpected queue result: shard-check"):
        ci_gate_queue.verify(listing("test-count", "shard-check"), SHARDS, lab=verdict({"test-count": "success"}))
    unit = verdict({"unit": "success"})
    jobs = listing("unit")
    assert ci_gate_queue.verify(jobs, SHARDS, lab=unit)
    next(job for job in jobs if job["name"] == "shard-check (3.12)").update(status="in_progress", conclusion=None)
    assert not ci_gate_queue.verify(jobs, SHARDS, lab=unit)
    next(job for job in jobs if job["name"] == "shard-check (3.12)").update(status="completed", conclusion="failure")
    with pytest.raises(ValueError, match="shard-check"):
        ci_gate_queue.verify(jobs, SHARDS, lab=unit)


@pytest.mark.feature("queue-lab-authority")
def test_a_listed_unit_matrix_waits_for_its_skipped_jobs_and_refuses_any_shard() -> None:
    unit = verdict({"unit": "success"})
    for name in ("unit-lost", SKIPPED_AS["unit"], "unit rerun (${{ matrix.python-version }}, ${{ matrix.shard }})"):
        assert not ci_gate_queue.verify(without(listing("unit"), name), SHARDS, lab=unit)
    for name in ("unit (3.12, 2)", "unit rerun (3.12, 2)"):
        jobs = listing("unit") + [{"id": 950, "name": name, "status": "completed", "conclusion": "success"}]
        with pytest.raises(ValueError, match="Unplanned"):
            ci_gate_queue.verify(jobs, SHARDS, lab=unit)
    lost = listing("unit")
    next(job for job in lost if job["name"] == "unit-lost").update(conclusion="success")
    with pytest.raises(ValueError, match="unit-lost"):
        ci_gate_queue.verify(lost, SHARDS, lab=unit)


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_a_lab_verdict_job_that_did_not_succeed_rejects_the_group(result: str) -> None:
    with pytest.raises(ValueError, match=f"lab verdict job ended {result}"):
        ci_gate_queue.verify(complete(), SHARDS, lab={"result": result, "outputs": {}})


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize("authoritative", ["[]", "null", '"unit"', "1", "{"])
def test_a_lab_verdict_without_an_authoritative_object_is_refused(authoritative: str) -> None:
    with pytest.raises(ValueError):
        ci_gate_queue.verify(complete(), SHARDS, lab={"result": "success", "outputs": {"authoritative": authoritative}})
    if authoritative != "{":
        with pytest.raises(ValueError, match=r"^The lab verdict published no authoritative object$"):
            ci_gate_queue.verify(complete(), SHARDS, lab=verdict({"unit": "success"}, authoritative=authoritative))


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize(
    "lab",
    [
        None,
        {"result": "success", "outputs": {"authoritative": "{}"}},
        {"result": "success", "outputs": {}},
        {"result": "skipped", "outputs": {}},
    ],
)
def test_an_empty_skipped_or_absent_lab_verdict_keeps_every_actions_verdict(lab: dict[str, Any] | None) -> None:
    assert ci_gate_queue.verify(complete(), SHARDS, lab=lab)
    for gate in GATES:
        with pytest.raises(ValueError):
            ci_gate_queue.verify(listing(gate), SHARDS, lab=lab)


@pytest.mark.feature("queue-lab-authority")
@pytest.mark.parametrize(
    "graded,lab,passes",
    [
        ((), {"result": "success", "outputs": {"authoritative": "{}"}}, True),
        (("test-count",), verdict({"test-count": "success"}), True),
        (("shard-check",), verdict({"shard-check": "success"}), True),
        (("unit",), verdict({"unit": "success"}), True),
        (tuple(GATES), verdict(dict.fromkeys(GATES, "success")), True),
        (("unit",), verdict({"unit": "failure"}), False),
        (("test-count",), verdict({"test-count": ""}), False),
        (("shard-check",), verdict({"shard-check": "success"}, authoritative="{}"), False),
        ((), {"result": "failure", "outputs": {}}, False),
        ((), {"result": "cancelled", "outputs": {}}, False),
    ],
)
def test_the_early_gate_and_the_summary_reach_the_same_verdict(
    graded: tuple[str, ...], lab: dict[str, Any], passes: bool
) -> None:
    assert verifier_passes(graded, lab) is passes
    assert summary_passes(graded, lab) is passes


@pytest.mark.feature("queue-lab-authority")
def test_watch_grades_every_poll_with_the_lab_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: [[{"ref": "refs/queue", "object": {"sha": "head"}}]])
    monkeypatch.setattr(ci_gate_queue, "read_jobs", lambda endpoint, size: listing("unit"))
    ci_gate_queue.watch("owner/repo", "123", "2", SHARDS, "refs/queue", "head", lab=verdict({"unit": "success"}))
    monkeypatch.setattr(ci_gate_queue, "api", lambda endpoint: (_ for _ in ()).throw(AssertionError("must not read")))
    with pytest.raises(ValueError, match="Lab verdict did not pass"):
        ci_gate_queue.watch("owner/repo", "123", "2", SHARDS, "refs/queue", "head", lab=verdict({"unit": "failure"}))


@pytest.mark.feature("queue-lab-authority")
def test_main_passes_the_lab_verdict_only_when_the_watcher_carries_it(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    values = {
        "GITHUB_EVENT_NAME": "merge_group",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "4",
        "GITHUB_REF": "refs/queue",
        "GITHUB_SHA": "head",
        "QUEUE_PLAN": '[{"shard": 2}, {"shard": 7}]',
        "LAB_VERDICT": json.dumps(verdict({"unit": "success"})),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ci_gate_queue, "watch", lambda *args, **kwargs: observed.append((args, kwargs)))
    ci_gate_queue.main()
    monkeypatch.delenv("LAB_VERDICT")
    ci_gate_queue.main()
    bound = ("owner/repo", "123", "4", [2, 7], "refs/queue", "head")
    assert observed == [(bound, {"lab": verdict({"unit": "success"})}), (bound, {})]
