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
from typing import Any

import pytest
import yaml

from scripts.ci_test_plugins import plugin_args
from tests.coverage_grade import Measurement, Result, Unmeasured, line_map

ROOT = Path(__file__).resolve().parents[2]
BASE = "2040086b88d9b29aa79a517cc4b9b39041708267"
CASES = json.loads((ROOT / "tests/fixtures/coverage_loss/measured.json").read_text())["cases"]


def module() -> ModuleType:
    return importlib.import_module("tests.coverage_loss")


def source(commit: str, path: str) -> str:
    return subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=ROOT, text=True)


def fixture_git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=Coverage proof", "-c", "user.email=coverage@example.invalid", *args],
        cwd=root,
        text=True,
    ).strip()


def fixture_commit(root: Path, path: str, original: str) -> str:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source(original, path))
    fixture_git(root, "add", path)
    fixture_git(root, "commit", "--allow-empty", "-qm", "measured source fixture")
    return fixture_git(root, "rev-parse", "HEAD")


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
@pytest.mark.parametrize("repaired", [False, True])
@pytest.mark.feature("coverage-loss-real-history")
def test_real_unchanged_losses_use_the_gate_grade(tmp_path: Path, case: dict[str, Any], repaired: bool) -> None:
    root = tmp_path / "source"
    root.mkdir()
    fixture_git(root, "init", "--initial-branch=fixture")
    path = case["path"]
    commits = {
        snapshot["commit"]: fixture_commit(root, path, snapshot["commit"]) for snapshot in reversed(case["snapshots"])
    }
    latest, *older = case["snapshots"]
    base = commits[latest["commit"]]
    baseline = {
        "commit": base,
        "tree": fixture_git(root, "rev-parse", "HEAD^{tree}"),
        "shards": 1,
        "executed": {path: latest["lines"]},
        "history": [{"commit": commits[item["commit"]], "executed": {path: item["lines"]}} for item in older],
    }
    original = case["repair_commit"] if repaired else case["head_commit"]
    head = fixture_commit(root, path, original)
    ran = case["repair_lines"] if repaired else case["head_lines"]
    measured = case["repair_measurement_commit"] if repaired else case["head_commit"]
    mapped = line_map(source(measured, path), source(original, path))
    lines = sorted({mapped[line] for line in ran if line in mapped})
    folder = tmp_path / "summaries"
    leg = folder / "coverage-loss-head-1"
    leg.mkdir(parents=True)
    (leg / "measurement.json").write_text(json.dumps({"head": head, "shard": 1, "shards": 1, "complete": True}))
    (leg / "executed-lines.json").write_text(json.dumps({".coverage": {path: lines}}))
    report = tmp_path / "report"
    report.mkdir()
    (report / "baseline.json").write_text(json.dumps(baseline))
    (report / "plan.json").write_text(
        json.dumps({"base": base, "head": head, "paths": [path], "reason": "", "shards": 1})
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.coverage_loss",
            "report",
            "--head",
            str(root),
            "--out",
            str(report),
            "--summaries",
            str(folder),
        ],
        cwd=ROOT,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    text = (report / "report.txt").read_text()
    assert text in result.stdout
    assert "not judged" not in text.lower()
    expected = set() if repaired else {f"{path}:{case['line']} ran on base {base} and no head test runs it"}
    assert {line for line in text.splitlines() if "and no head test runs it" in line} == expected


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
    context = jobs["coverage-loss-head"]["with"]["command"]
    assert jobs["coverage-loss-head"]["with"]["recipe"] == "job"
    assert '"paths": "tests/"' in context
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    measure = next(step for step in action["runs"]["steps"] if step.get("name", "").startswith("Measure every test"))
    assert measure["if"] == "github.event.inputs.proof == 'coverage-loss'"
    assert "!cancelled()" in jobs["coverage-loss-report"]["if"]
    for name in ("test.yml", "dev-push.yml", "dev-short.yml"):
        assert "coverage-loss" not in (ROOT / ".github/workflows" / name).read_text()


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_proof_uses_the_canonical_gate_base_and_grader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse
    from unittest.mock import Mock

    from scripts.ci_gate_dispatch import gate_base
    from tests import coverage_ratchet

    proof = module()
    expected = ({}, Measurement(BASE, {}, lambda _: ""), Result(BASE, {}))
    grade = Mock(return_value=expected)
    monkeypatch.setattr(coverage_ratchet, "_grade", grade)
    args = argparse.Namespace()
    summaries = [tmp_path / "summary.json"]
    assert proof._grade(args, summaries, tmp_path) is expected
    grade.assert_called_once_with(args, summaries, tmp_path)
    assert proof.gate_base is gate_base


@pytest.mark.feature("coverage-proof-isolates-nested-pytest")
def test_coverage_options_do_not_reach_a_nested_proof_runner(tmp_path: Path) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    step = next(step for step in action["runs"]["steps"] if step.get("name") == "Run selected tests")
    line = next(line for line in step["run"].splitlines() if ' "${paths[@]}"' in line)
    invocation = shlex.split(line.partition(' "${paths[@]}"')[0])
    invocation = invocation[invocation.index("python") :]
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


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_head_measurements_keep_gate_collection_and_crash_status() -> None:
    gate = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    unit = next(step for step in gate["jobs"]["unit"]["steps"] if step.get("name") == "Run tests")
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    run = next(step for step in action["runs"]["steps"] if step.get("name") == "Run selected tests")
    assert '"${plugins[@]}"' in run["run"]
    carried = plugin_args(ROOT / ".github/workflows/test.yml")
    for plugin in ("anyio", "xdist.looponfail", "legacypath", "doctest", "pastebin", "junitxml"):
        assert f"-p no:{plugin}" in unit["run"]
        assert f"no:{plugin}" in carried
    assert run.get("continue-on-error", False) is False


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize("measured", [True, False])
def test_head_node_hook_reaches_pytest_without_a_reserved_environment_write(tmp_path: Path, measured: bool) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    measure = next(step for step in steps if step.get("name", "").startswith("Measure every test"))
    run = next(step for step in steps if step.get("name") == "Run selected tests")
    environment = tmp_path / "github-env"
    observed = tmp_path / "node-options"
    binary = tmp_path / "python"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "if sys.argv[1:3] == ['-m', 'scripts.ci_cpu_quota']:\n"
        "    print(1)\n"
        "elif sys.argv[1:3] == ['-m', 'scripts.ci_test_plugins']:\n"
        f"    os.chdir({str(ROOT)!r})\n"
        "    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
        "elif sys.argv[1] == '-c':\n"
        "    Path(os.environ['OBSERVED_NODE_OPTIONS']).write_text(os.environ.get('NODE_OPTIONS', ''))\n"
        "    print('1 passed')\n"
    )
    binary.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_ENV": str(environment),
        "GITHUB_WORKSPACE": str(ROOT),
        "COVERAGE_SHARD": "1",
        "RUNNER_TEMP": str(tmp_path),
        "TEST_PATHS": "tests/",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "NODE_OPTIONS": "--trace-warnings",
        "OBSERVED_NODE_OPTIONS": str(observed),
    }
    env.pop("COVERAGE_NODE_OPTIONS", None)
    if measured:
        subprocess.run(["bash", "-e", "-c", measure["run"]], cwd=tmp_path, env=env, check=True)
        for line in environment.read_text().splitlines():
            key, _, value = line.partition("=")
            assert key != "NODE_OPTIONS", "GitHub refuses NODE_OPTIONS in its environment file"
            env[key] = value
    result = subprocess.run(["bash", "-e", "-c", run["run"]], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed.read_text() == (f"--require {ROOT}/tests/node_capture.cjs" if measured else "--trace-warnings")


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_head_inventory_is_collected_before_instrumentation_and_timed_tests(tmp_path: Path) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    inventory = next(step for step in steps if "collected.json" in step.get("run", ""))
    measure = next(step for step in steps if step.get("name", "").startswith("Measure every test"))
    assert inventory["if"] == measure["if"]
    assert steps.index(inventory) < steps.index(measure)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_inventory.py").write_text("def test_inventory():\n    assert False\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        ["bash", "-e", "-c", inventory["run"]], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((tmp_path / "collected.json").read_text()) == ["tests/test_inventory.py::test_inventory"]


def proof_steps(job: str) -> list[dict[str, Any]]:
    return yaml.safe_load((ROOT / f".github/jobs/proofs/{job}/action.yml").read_text())["runs"]["steps"]


def restoring(steps: list[dict[str, Any]]) -> dict[str, Any]:
    found = [step for step in steps if (step.get("with") or {}).get("path") == "~/dev-durations"]
    assert len(found) == 1, "the proof restores no stored durations, so it judges the committed list"
    return found[0]


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_proof_and_the_gate_take_their_durations_from_the_same_list() -> None:
    gate = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["split"]["steps"]
    kept = next(step for step in gate if step.get("name") == "Take the times an earlier gate kept")
    lookup = restoring(proof_steps("coverage-loss"))
    assert lookup["uses"] == kept["uses"]
    assert lookup["with"] == {**kept["with"], "key": "durations-merged-${{ github.sha }}"}
    assert lookup["if"] == "fromJSON(inputs.context).mode == 'plan'"


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize("key", ["durations-merged-abc", ""])
def test_every_leg_restores_the_one_list_the_plan_recorded(tmp_path: Path, key: str) -> None:
    planned, leg = proof_steps("coverage-loss"), proof_steps("focused-tests")
    lookup, restore = restoring(planned), restoring(leg)
    record = next(step for step in planned if "durations-key" in step.get("run", ""))
    keep = next(step for step in planned if step.get("name") == "Keep the exact base and scope for the report")
    assert planned.index(lookup) < planned.index(record) < planned.index(keep)
    assert record["env"] == {"DURATIONS_KEY": f"${{{{ steps.{lookup['id']}.outputs.cache-matched-key }}}}"}
    (tmp_path / keep["with"]["path"]).mkdir()
    environment = {**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "output")}
    subprocess.run(
        ["bash", "-e", "-c", record["run"]], cwd=tmp_path, env={**environment, "DURATIONS_KEY": key}, check=True
    )
    download = next(step for step in leg if (step.get("with") or {}).get("name") == keep["with"]["name"])
    (tmp_path / keep["with"]["path"]).rename(download["with"]["path"].replace("${{ runner.temp }}", str(tmp_path)))
    read = next(step for step in leg if "durations-key" in step.get("run", ""))
    subprocess.run(["bash", "-e", "-c", read["run"]], cwd=tmp_path, env=environment, check=True)
    assert (tmp_path / "output").read_text() == f"key={key}\n"
    assert restore["with"] == {
        "path": "~/dev-durations",
        "key": f"${{{{ steps.{read['id']}.outputs.key }}}}",
        "fail-on-cache-miss": True,
    }
    proof = "github.event.inputs.proof == 'coverage-loss'"
    assert [step["if"] for step in (download, read)] == [proof, proof]
    assert restore["if"] == f"{proof} && steps.{read['id']}.outputs.key != ''"
    assert not any(step.get("continue-on-error") for step in (download, read, restore))


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize("restored", [True, False])
def test_a_leg_judges_the_restored_list_and_invents_no_duration(tmp_path: Path, restored: bool) -> None:
    steps = proof_steps("focused-tests")
    adopt = next(step for step in steps if "tests.dev_durations" in step.get("run", ""))
    inventory = next(step for step in steps if "collected.json" in step.get("run", ""))
    measure = next(step for step in steps if step.get("name", "").startswith("Measure every test"))
    assert adopt["if"] == measure["if"]
    assert steps.index(inventory) < steps.index(restoring(steps)) < steps.index(adopt) < steps.index(measure)
    committed, merged = {"tests/test_old.py::test_a": 1.0}, {"tests/test_new.py::test_b": 2.0}
    (tmp_path / ".test_durations").write_text(json.dumps(committed))
    if restored:
        (tmp_path / "dev-durations").mkdir()
        (tmp_path / "dev-durations/.test_durations").write_text(json.dumps(merged))
        (tmp_path / "dev-durations/.test_durations-3.12").write_text(json.dumps({"tests/test_new.py::test_c": 3.0}))
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(ROOT)}
    result = subprocess.run(["bash", "-e", "-c", adopt["run"]], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = {**merged, "tests/test_new.py::test_c": 3.0} if restored else committed
    assert json.loads((tmp_path / ".test_durations").read_text()) == expected


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_measured_legs_keep_every_file_and_route_docker(tmp_path: Path) -> None:
    suite = tmp_path / "tests"
    suite.mkdir()
    durations = {}
    for n in range(12):
        path = suite / f"test_{n}.py"
        path.write_text("def test_one(): pass\n")
        durations[f"tests/test_{n}.py::test_one"] = 200.0
    (suite / "test_docker.py").write_text("import pytest\npytestmark = pytest.mark.docker\ndef test_image(): pass\n")
    (suite / "test_new.py").write_text("def test_new(): pass\n")
    durations["tests/test_docker.py::test_image"] = 900.0
    legs = module().head_legs(tmp_path, durations)
    selections = [path for leg in legs for path in leg["paths"]]
    assert len(selections) == len(set(selections)) == 14
    assert set(selections) == {path.relative_to(tmp_path).as_posix() for path in suite.glob("test_*.py")}
    assert len(legs) > len(module().head_legs(tmp_path, {node: 1.0 for node in durations}))
    for leg in legs:
        assert leg["pool"] == ("standard" if "tests/test_docker.py" in leg["paths"] else "batch")
        assert leg["minutes"] * 60 >= 2 * leg["seconds"] + 300
    assert [leg["leg"] for leg in legs] == list(range(1, len(legs) + 1))


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_coverage_matrix_runs_the_persisted_selection_and_budget() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]
    for name, group in (("coverage-loss-head", "batch"), ("coverage-loss-docker", "standard")):
        job = jobs[name]["with"]
        assert job["pool"] == "standard"
        assert '"minutes": 45' in job["command"]
        assert f").{group} " in jobs[name]["strategy"]["matrix"]
        assert name in jobs["coverage-loss-report"]["needs"]
    steps = proof_steps("focused-tests")
    choose = next(step for step in steps if "tests.coverage_loss select" in step.get("run", ""))
    install = next(step for step in steps if step.get("name") == "Install dependencies")
    run = next(step for step in steps if step.get("name") == "Run selected tests")
    assert steps.index(install) < steps.index(choose) < steps.index(run)
    measure = next(step for step in steps if step.get("name", "").startswith("Measure every test"))
    assert "--shard " not in measure["run"]
    stamp = next(step for step in steps if "tests.coverage_loss stamp" in step.get("run", ""))
    assert "--plan " in stamp["run"]


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_coverage_parallel_limit_keeps_every_planned_part(tmp_path: Path) -> None:
    suite = tmp_path / "tests"
    suite.mkdir()
    durations = {}
    for index in range(20):
        name = f"tests/test_{index}.py"
        (tmp_path / name).write_text("def test_one(): pass\n")
        durations[f"{name}::test_one"] = 620.0
    legs = module().head_legs(tmp_path, durations)
    assert len(legs) == 20
    assert {path for leg in legs for path in leg["paths"]} == {node.partition("::")[0] for node in durations}
    jobs = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]
    for name, limit in (("coverage-loss-head", 6), ("coverage-loss-docker", 1)):
        assert jobs[name]["strategy"]["max-parallel"] == limit
        assert jobs[name]["strategy"]["fail-fast"] is False


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_stamp_keeps_the_dynamic_expected_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proof = module()
    monkeypatch.setattr(proof, "git", lambda *args, **kwargs: "measured-head")
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"head": "measured-head", "shards": 2, "legs": [{"leg": 1}, {"leg": 2}]}))
    out = tmp_path / "coverage-loss-head-2"
    assert proof.main(["stamp", "--shard", "2", "--plan", str(plan), "--out", str(out)]) == 0
    receipt = json.loads((out / "measurement.json").read_text())
    assert receipt == {"head": "measured-head", "shard": 2, "shards": 2, "complete": True}
    (out / "executed-lines.json").write_text("{}")
    with pytest.raises(Unmeasured, match="shard 1"):
        proof.measurements(tmp_path, "measured-head", 2)


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_planning_works_with_only_the_declared_planner_dependencies(tmp_path: Path) -> None:
    import importlib.util

    steps = proof_steps("coverage-loss")
    install = next(step["run"] for step in steps if "pip install" in step.get("run", ""))
    declared = {word.partition("==")[0].lower() for word in shlex.split(install)}
    dependencies = tmp_path / "dependencies"
    dependencies.mkdir()
    for package, name in (("coverage", "coverage"), ("pyyaml", "yaml")):
        if package in declared:
            spec = importlib.util.find_spec(name)
            assert spec is not None and spec.submodule_search_locations
            (dependencies / name).symlink_to(next(iter(spec.submodule_search_locations)), target_is_directory=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_one.py").write_text("def test_one(): pass\n")
    code = (
        "import json,sys; from pathlib import Path; from tests.coverage_loss import head_legs; "
        "print(json.dumps(head_legs(Path(sys.argv[1]), {'tests/test_one.py::test_one': 1.0})))"
    )
    result = subprocess.run(
        [sys.executable, "-S", "-c", code, str(tmp_path)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(dependencies), str(ROOT)))},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)[0]["paths"] == ["tests/test_one.py"]


@pytest.mark.feature("coverage-ratchet-helper-mutation-verdict")
def test_planning_does_not_load_the_unused_ratchet() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.modules['tests.coverage_ratchet'] = None; from tests.coverage_loss import head_legs",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
