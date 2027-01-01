"""A proof that runs the whole suite waits while a full gate on dev has unfinished test parts."""

import re
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from scripts import ci_gate_wait
from scripts.ci_budget.rate_limit import MAX_WAIT
from scripts.ci_lab.expressions import holds
from tests.test_ci_anton_runners import LIGHT, pool

ROOT = Path(__file__).resolve().parents[2]
JOB = "gate-wait"
WHOLE = ["tests-one", "tests-docker", "coverage-loss-plan"]
DEV = "refs/heads/dev"
GATE = {"id": 7, "status": "in_progress", "html_url": "https://github.test/runs/7"}


def jobs() -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    return document["jobs"]


def starts(job: str, proof: str, tests: str, ref: str, waited: str = "skipped") -> bool:
    condition = jobs()[job]["if"].replace("contains(inputs.tests, ' ')", str(" " in tests).lower())
    return holds(
        condition,
        {"inputs.proof": proof, "inputs.tests": tests, "github.ref": ref, f"needs.{JOB}.result": waited},
    )


@pytest.fixture
def waiter(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    clock = [0.0]
    monkeypatch.setattr(ci_gate_wait.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ci_gate_wait.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return ci_gate_wait


def parts(*statuses: str) -> list[dict[str, str]]:
    units = [{"name": f"unit (3.12, {number})", "status": status} for number, status in enumerate(statuses, 1)]
    return [{"name": "sonar", "status": "in_progress"}, *units]


@pytest.mark.parametrize(
    ("proof", "tests", "ref"),
    [
        ("tests", "tests/", "refs/heads/branch"),
        ("tests-docker", "tests/", "refs/heads/branch"),
        ("coverage-loss", "", DEV),
    ],
)
@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_both_kinds_of_whole_proof_start_only_after_the_wait(proof: str, tests: str, ref: str) -> None:
    assert starts(JOB, proof, tests, ref)
    [job] = [name for name in WHOLE if starts(name, proof, tests, ref, "success")]
    assert jobs()[job]["needs"] == JOB
    assert [starts(job, proof, tests, ref, ended) for ended in ("failure", "cancelled")] == [False, False]


@pytest.mark.parametrize("proof", ["tests", "tests-docker"])
@pytest.mark.parametrize("tests", ["tests/test_a.py", "tests/ci", "tests/test_a.py tests/test_b.py"])
@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_a_proof_of_named_tests_starts_at_once(proof: str, tests: str) -> None:
    assert not starts(JOB, proof, tests, DEV)
    ready = [name for name in ("tests-one", "tests-plan", "tests-docker") if starts(name, proof, tests, DEV)]
    assert len(ready) == 1
    assert "needs" not in jobs()["tests-plan"]


@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_the_wait_takes_no_test_runner_and_ends_before_its_job() -> None:
    spec = jobs()[JOB]
    assert spec["runs-on"] == pool(LIGHT)
    assert spec["permissions"] == {"actions": "read", "contents": "read"}
    limit = re.search(r"python -m scripts\.ci_gate_wait --minutes (\d+)", spec["steps"][-1]["run"])
    assert limit is not None
    assert 30 < int(limit[1]) < spec["timeout-minutes"] - MAX_WAIT / 60


@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_a_docker_refusal_comes_before_the_wait() -> None:
    refusal, wait = jobs()[JOB]["steps"][-2:]
    assert (refusal["if"], refusal["run"]) == ("inputs.proof == 'tests'", "python -m scripts.ci_proof_legs docker")
    assert "ci_gate_wait" in wait["run"]


@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_the_proof_is_held_until_every_test_part_of_the_gate_ended(
    waiter: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = [parts(), parts("completed", "in_progress", "queued"), parts("completed", "completed", "completed")]
    monkeypatch.setattr(waiter, "gate_runs", lambda repository: [GATE])
    monkeypatch.setattr(waiter, "read_jobs", lambda endpoint, size: answers.pop(0))
    waiter.wait("o/r", 60)
    said = capsys.readouterr().out.splitlines()
    assert answers == []
    assert "Waiting for the full gate https://github.test/runs/7: its test parts have not started" in said[0]
    assert "2 of 3 test parts unfinished" in said[1]
    assert said[-1].startswith("::notice") and "the proof starts" in said[-1]


@pytest.mark.parametrize("status", ["completed", "pending"])
@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_an_ended_gate_and_one_held_behind_another_hold_no_proof(
    waiter: ModuleType, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    monkeypatch.setattr(waiter, "gate_runs", lambda repository: [{**GATE, "status": status}])
    assert waiter.busy("o/r") == []


@pytest.mark.feature("whole-proofs-wait-for-gate")
def test_the_longest_wait_ends_with_a_warning_and_the_proof_starts(
    waiter: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(waiter, "gate_runs", lambda repository: [GATE])
    monkeypatch.setattr(waiter, "read_jobs", lambda endpoint, size: parts("in_progress"))
    waiter.wait("o/r", 60)
    assert waiter.time.monotonic() == 3600
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("::warning") and "60 minutes" in last and "runs/7" in last


@pytest.mark.feature("whole-proofs-wait-for-gate")
@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("gh", 60), ValueError("no JSON"), KeyError("workflow_runs")]
)
def test_an_unreadable_answer_is_asked_again(
    waiter: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    answers: list[Exception | list[Any]] = [error, []]

    def read(repository: str) -> list[Any]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(waiter, "gate_runs", read)
    waiter.wait("o/r", 60)
    assert answers == []
    assert "GitHub did not name the running gates" in capsys.readouterr().out
