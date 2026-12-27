from __future__ import annotations

import importlib
import json
import os
import shlex
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from tests.coverage_grade import Measurement, Result, Unmeasured, grade, line_map

ROOT = Path(__file__).resolve().parents[2]
BASE = "2040086b88d9b29aa79a517cc4b9b39041708267"
CASES = [
    ("e1b47d1c44", "scripts/swarm/reboot.py", 145),
    ("a0683f8aaa", "scripts/hub/inbox_wake.py", 156),
    ("de4ced4f0c", "scripts/tick/quota_path.py", 49),
    ("69f9dbb235", "scripts/hive/orders.py", 574),
]


def module() -> ModuleType:
    return importlib.import_module("scripts.ci_coverage_loss")


def source(commit: str, path: str) -> str:
    return subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=ROOT, text=True)


@pytest.mark.parametrize("landing,path,line", CASES)
@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_real_unchanged_losses_use_the_gate_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, landing: str, path: str, line: int, repaired: bool
) -> None:
    proof = module()
    old, new = source(BASE, path), source(landing, path)
    before = {old_line for old_line, new_line in line_map(old, new).items() if new_line == line}
    assert len(before) == 1
    base = Measurement(BASE, {path: before}, lambda wanted: old if wanted == path else None)
    head = {path: {line} if repaired else set()}
    result = grade(head, lambda wanted: new if wanted == path else None, iter([base]))
    monkeypatch.setattr(proof, "_grade", lambda *args: (head, base, result))
    text = proof.judge(Namespace(base=BASE, head=ROOT), [tmp_path / "summary.json"], {path})
    named = f"{path}:{line} ran on base {BASE} and no head test runs it"
    assert (named in text) is not repaired


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_a_loss_outside_the_landing_is_left_to_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    proof = module()
    path, other = "scripts/changed.py", "scripts/untouched.py"
    base = Measurement(BASE, {path: {1}, other: {1}}, lambda _: "x = 1\n")
    monkeypatch.setattr(proof, "_grade", lambda *args: ({}, base, Result(BASE, {path: [1], other: [1]})))
    text = proof.judge(Namespace(base=BASE, head=ROOT), [], {path})
    assert f"{path}:1 ran on base" in text
    assert other not in text


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_a_missing_measurement_names_every_unjudged_file(monkeypatch: pytest.MonkeyPatch) -> None:
    proof = module()

    def missing(*args: object) -> None:
        raise Unmeasured("head shard coverage missing")

    monkeypatch.setattr(proof, "_grade", missing)
    text = proof.judge(Namespace(base=BASE, head=ROOT), [], {"scripts/one.py", "scripts/two.py"})
    assert "scripts/one.py: not judged: head shard coverage missing" in text
    assert "scripts/two.py: not judged: head shard coverage missing" in text
    assert "no lost line" not in text.lower()


@pytest.mark.parametrize("head,shard,complete", [("another", 1, True), ("head", 2, True), ("head", 1, False)])
@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_partial_or_wrong_head_receipts_are_never_graded(tmp_path: Path, head: str, shard: int, complete: bool) -> None:
    proof = module()
    leg = tmp_path / "coverage-loss-head-1"
    leg.mkdir()
    (leg / "measurement.json").write_text(json.dumps({"head": head, "shard": shard, "shards": 1, "complete": complete}))
    (leg / "executed-lines.json").write_text("{}")
    with pytest.raises(Unmeasured):
        proof.measurements(tmp_path, "head", 1)


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_optional_proof_collects_all_head_tests_without_a_round_or_gate_dependency() -> None:
    module()
    workflow = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    assert "coverage-loss" in workflow[True]["workflow_dispatch"]["inputs"]["proof"]["options"]
    jobs = workflow["jobs"]
    assert "refs/heads/dev" in jobs["coverage-loss-plan"]["if"]
    assert jobs["coverage-loss-head"]["needs"] == "coverage-loss-plan"
    context = jobs["coverage-loss-head"]["steps"][-1]["with"]["context"]
    assert '"paths": "tests/"' in context
    assert '"coverage"' in context
    assert "!cancelled()" in jobs["coverage-loss-report"]["if"]
    for name in ("test.yml", "dev-push.yml", "dev-short.yml"):
        assert "coverage-loss" not in (ROOT / ".github/workflows" / name).read_text()


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_proof_uses_the_canonical_gate_base_and_grader() -> None:
    proof = module()
    from scripts.ci_gate_dispatch import gate_base
    from tests.coverage_ratchet import _grade

    assert proof._grade is _grade
    assert proof.gate_base is gate_base


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_coverage_options_do_not_reach_a_nested_proof_runner(tmp_path: Path) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    step = next(step for step in action["runs"]["steps"] if step.get("name") == "Run selected tests")
    line = next(line for line in step["run"].splitlines() if ' "${paths[@]}"' in line)
    invocation = shlex.split(line.partition(' "${paths[@]}"')[0])
    invocation[0] = sys.executable
    fixture = tmp_path / "test_environment.py"
    fixture.write_text("import os\ndef test_nested_environment():\n    assert not os.getenv('PYTEST_ADDOPTS')\n")
    result = subprocess.run(
        [*invocation, str(fixture)],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_ADDOPTS": "-q"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
