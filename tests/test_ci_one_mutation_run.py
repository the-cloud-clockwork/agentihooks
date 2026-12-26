"""The Tests workflow holds no mutation job, and the run in Proofs holds them all and lists what survived."""

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_gate_dispatch
from scripts.ci_mutation import merge
from scripts.feature_checks import one_mutation_run, pages_from_home
from scripts.swarm import fresh_proof
from tests import mutation_run
from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _gate() -> dict[str, Any]:
    return load_yaml(ROOT / ".github/workflows/test.yml")["jobs"]


@pytest.mark.feature("one-mutation-run")
def test_the_tests_workflow_holds_no_job_of_the_mutation_run() -> None:
    jobs = _gate()
    assert not set(mutation_run.JOBS) & set(jobs)
    assert len(mutation_run.jobs()) == len(mutation_run.JOBS) == 8
    graded = [
        f"{name}: {step.get('name')}"
        for name, job in jobs.items()
        for step in job.get("steps", [])
        if "-m scripts.ci_mutation" in step.get("run", "")
    ]
    assert graded == []


@pytest.mark.feature("one-mutation-run")
def test_the_wiring_names_the_mutation_jobs_only_where_they_run() -> None:
    wiring = json.loads((ROOT / ".github/gate-wiring.json").read_text())
    assert not [key for key in wiring["not_gates"] if key.startswith("test.yml/mutation")]
    assert wiring["lab_gates"]["lab/mutation"]["replaces"] == "proofs.yml/gate-mutation"
    assert one_mutation_run.HELD == {
        f"{ci_gate_dispatch.PROOFS}/{mutation_run.TAKEN.get(name, name)}" for name in mutation_run.JOBS
    }


@pytest.mark.feature("one-mutation-run")
def test_the_closing_job_of_the_mutation_run_lists_a_survivor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    closing = {step.get("name"): step for step in mutation_run.jobs()["mutation"]["steps"]}
    command = shlex.split(closing["Merge the shard reports"]["run"].replace('"$(jq length <<< "$SHARDS")"', "1"))
    assert command[:3] == ["python", "-m", "scripts.ci_mutation.merge"]
    row = {"name": "scripts.a.x_f__mutmut_1", "status": "survived", "lines": [4]}
    entry = {"path": "scripts/a.py", "counts": {"survived": 1}, "failures": [row]}
    report = {
        "files": [{**entry, "untouched_survivors": [], "cleared": []}],
        "not_mutated": [],
        "failed": True,
        "shard": {"index": 0, "expected": 1, "graded": 1},
    }
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / command[3] / f"{command[command.index('--prefix') + 1]}0"
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps(report))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert merge.main(command[3:]) == 1, capsys.readouterr().out
    assert "| scripts/a.py | scripts.a.x_f__mutmut_1 | survived | 4 |" in summary.read_text()


@pytest.mark.feature("one-mutation-run")
def test_the_live_check_is_registered_and_fails_on_a_second_copy_or_a_lost_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert fresh_proof.CHECKS["one-mutation-run"] is one_mutation_run.single
    assert one_mutation_run.misplaced() == []
    table = dict.fromkeys(one_mutation_run.HELD | {one_mutation_run.START}, "light")
    monkeypatch.setattr(pages_from_home, "read", lambda url: {pages_from_home.CLASSES: json.dumps(table)}[url])
    assert one_mutation_run.single(tmp_path)
    table["test.yml/mutation-plan"] = "standard"
    del table["proofs.yml/gate-mutation"]
    assert one_mutation_run.misplaced(tmp_path) == ["proofs.yml/gate-mutation", "test.yml/mutation-plan"]
    assert not one_mutation_run.single(tmp_path)
