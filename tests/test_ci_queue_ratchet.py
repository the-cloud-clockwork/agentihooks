import fnmatch
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_dev_reuse, ci_gate_queue
from tests.test_ci_dev_reuse import HEAD, REPOSITORY, evidence
from tests.test_ci_gate_queue import complete

pytestmark = pytest.mark.unit

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/test.yml"


def _ratchet() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["coverage-ratchet"]


def _holds(condition: str, values: dict[str, str]) -> bool:
    condition = condition.removeprefix("${{").removesuffix("}}")
    for expression, value in values.items():
        condition = condition.replace(expression, value)
    process = subprocess.run(["bash", "-c", f"[[ {condition} ]]"], capture_output=True, text=True)
    assert process.returncode in {0, 1}, process.stderr
    return process.returncode == 0


@pytest.mark.feature("coverage-ratchet-refuses-a-queue-entry-before-it-merges")
def test_a_merge_group_that_stops_testing_a_line_is_refused_before_it_merges() -> None:
    queued = {"!cancelled()": "1 == 1", "github.event_name": "'merge_group'", "needs.unit.result": "'success'"}
    assert _holds(_ratchet()["if"], queued)
    jobs = complete()
    ratchet = next(job for job in jobs if job["name"] == "coverage-ratchet")
    ratchet.update(status="in_progress", conclusion=None)
    assert ci_gate_queue.verify(jobs, [2, 7]) is False
    ratchet.update(status="completed", conclusion="failure")
    with pytest.raises(ValueError, match="coverage-ratchet"):
        ci_gate_queue.verify(jobs, [2, 7])


@pytest.mark.feature("coverage-ratchet-refuses-a-queue-entry-before-it-merges")
@pytest.mark.parametrize("conclusion", ["success", "failure", "skipped"])
def test_a_dev_push_takes_the_queue_verdict_only_for_the_units_it_copies(tmp_path: Path, conclusion: str) -> None:
    _, _, folder = evidence(tmp_path)
    jobs = [json.loads(line) for line in (folder / "jobs.jsonl").read_text().splitlines()]
    jobs = [{**job, "conclusion": conclusion} if job["name"] == "coverage-ratchet" else job for job in jobs]
    (folder / "jobs.jsonl").write_text("".join(json.dumps(job) + "\n" for job in jobs))
    source = ci_dev_reuse.select_source(tmp_path, HEAD, REPOSITORY)
    assert source == (123 if conclusion == "success" else None)
    steps = {step.get("name"): step for step in _ratchet()["steps"]}
    copied = {"needs.select.outputs.source": "'123'", "github.event_name": "'push'"}
    measured = {"needs.select.outputs.source": "''", "github.event_name": "'push'"}
    for name in ("Restore the exact coverage baseline", "Check out the base grader", "Hold every line the base ran"):
        assert not _holds(steps[name]["if"], copied)
        assert _holds(steps[name]["if"], measured)
    verdict = steps["Take the passed queue run's verdict for this tree"]
    assert _holds(verdict["if"], copied) and not _holds(verdict["if"], measured)


@pytest.mark.feature("coverage-ratchet-refuses-a-queue-entry-before-it-merges")
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "skipped"])
def test_the_queue_gate_summary_requires_the_ratchet_to_succeed_in_a_merge_group(conclusion: str) -> None:
    [step, *_] = yaml.safe_load(WORKFLOW.read_text())["jobs"]["gate-required"]["steps"]
    assert '["select", "split", "shard-check", "test-count", "collect", "coverage-ratchet"]' in step["run"]
    needs: dict[str, dict[str, Any]] = {
        name: {"result": "success"} for name in ("select", "split", "shard-check", "test-count", "collect")
    }
    needs["select"]["outputs"] = {"scope": "full"}
    needs |= {
        "unit": {"result": "success"},
        "unit-lost": {"result": "skipped"},
        "unit-rerun": {"result": "skipped"},
        "queue-fail-fast": {"result": "success"},
        "lint-actions": {"result": "skipped"},
        "coverage-ratchet": {"result": conclusion},
    }
    env = {"PATH": "/usr/bin:/bin", "EVENT": "merge_group", "NEEDS": json.dumps(needs), "MUTATION": "false"}
    process = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    assert (process.returncode == 0) == (conclusion == "success"), process.stdout + process.stderr


def _summary_passes(unit: str, lost: str, rerun: str, ratchet: str) -> bool:
    [step, *_] = yaml.safe_load(WORKFLOW.read_text())["jobs"]["gate-required"]["steps"]
    needs: dict[str, dict[str, Any]] = {
        name: {"result": "success"} for name in ("select", "split", "shard-check", "test-count", "collect")
    }
    needs["select"]["outputs"] = {"scope": "full"}
    needs |= {
        "unit": {"result": unit},
        "unit-lost": {"result": lost},
        "unit-rerun": {"result": rerun},
        "queue-fail-fast": {"result": "success"},
        "lint-actions": {"result": "skipped"},
        "coverage-ratchet": {"result": ratchet},
    }
    env = {"PATH": "/usr/bin:/bin", "EVENT": "merge_group", "NEEDS": json.dumps(needs), "MUTATION": "false"}
    return subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True).returncode == 0


def _lost_shard(lost: str, rerun: str, ratchet: str) -> list[dict[str, Any]]:
    jobs = [job for job in complete() if not job["name"].startswith("unit rerun")]
    results = {"unit (3.12, 7)": "failure", "unit-lost": lost, "coverage-ratchet": ratchet}
    jobs = [{**job, "conclusion": results.get(job["name"], job["conclusion"])} for job in jobs]
    return jobs + [{"id": 100, "name": "unit rerun (3.12, 7)", "status": "completed", "conclusion": rerun}]


@pytest.mark.feature("coverage-ratchet-refuses-a-queue-entry-before-it-merges")
@pytest.mark.parametrize("original", ["failure", "cancelled"])
def test_a_merge_group_whose_lost_shards_were_rerun_is_graded_on_the_rerun_legs(original: str) -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    ratchet = workflow["coverage-ratchet"]
    recovered = {"!cancelled()": "1 == 1", "needs.unit.result": f"'{original}'", "needs.unit-rerun.result": "'success'"}
    assert _holds(ratchet["if"], recovered | {"github.event_name": "'merge_group'"})
    for event in ("'push'", "'workflow_dispatch'"):
        assert not _holds(ratchet["if"], recovered | {"github.event_name": event})
    assert "unit-rerun" in ratchet["needs"] and workflow["unit-rerun"]["steps"] == workflow["unit"]["steps"]
    [upload] = [
        step for step in workflow["unit-rerun"]["steps"] if step.get("name") == "Upload the executed lines summary"
    ]
    leg = upload["with"]["name"].replace("${{ matrix.python-version }}", "3.12").replace("${{ matrix.shard }}", "7")
    patterns = [step["with"]["pattern"] for step in ratchet["steps"] if "pattern" in (step.get("with") or {})]
    assert any(fnmatch.fnmatchcase(leg, pattern) for pattern in patterns)
    jobs = _lost_shard("success", "success", "success")
    assert ci_gate_queue.verify(jobs, [2, 7], lost=lambda job: True)
    assert _summary_passes(original, "success", "success", "success")
    assert not _summary_passes(original, "success", "success", "skipped")


@pytest.mark.feature("coverage-ratchet-refuses-a-queue-entry-before-it-merges")
@pytest.mark.parametrize(("lost", "rerun"), [("failure", "skipped"), ("success", "failure"), ("success", "cancelled")])
def test_a_merge_group_with_a_failed_shard_that_was_not_recovered_is_refused(lost: str, rerun: str) -> None:
    unrecovered = {
        "!cancelled()": "1 == 1",
        "github.event_name": "'merge_group'",
        "needs.unit.result": "'failure'",
        "needs.unit-rerun.result": f"'{rerun}'",
    }
    assert not _holds(_ratchet()["if"], unrecovered)
    with pytest.raises(ValueError):
        ci_gate_queue.verify(_lost_shard(lost, rerun, "skipped"), [2, 7], lost=lambda job: lost == "success")
    assert not _summary_passes("failure", lost, rerun, "skipped")
