from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/test.yml"
ACTION = ROOT / ".github/jobs/proofs/focused-tests/action.yml"


def _unit_run(document: dict) -> str:
    return next(step["run"] for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")


def _disables(command: str) -> list[str]:
    return re.findall(r"(?:^|\s)-p\s+(no:[\w.-]+)(?=\s|$)", command)


def _read(workflow: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scripts.ci_test_plugins", str(workflow)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.feature("ci-pytest-plugin-parity")
@pytest.mark.parametrize("extra", ["", " -p no:parity_sentinel"])
@pytest.mark.parametrize("timeout, method", [("60", "thread"), ("73", "signal")])
def test_focused_callers_pass_every_full_check_disable(tmp_path: Path, extra: str, timeout: str, method: str) -> None:
    for name in ("proofs", "dev-short"):
        workflow = yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())
        assert any(
            step.get("uses") == "./.github/jobs/proofs/focused-tests"
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
        )
    document = yaml.safe_load(WORKFLOW.read_text())
    step = next(step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")
    step["run"] = (
        step["run"]
        .replace("-p no:anyio", f"-p no:anyio{extra}")
        .replace("--timeout=60", f"--timeout={timeout}")
        .replace("--timeout-method=thread", f"--timeout-method={method}")
    )
    source = tmp_path / "test.yml"
    source.write_text(yaml.safe_dump(document))
    expected = _disables(_unit_run(document))
    assert expected
    capture = tmp_path / "pytest-args.json"
    binary = tmp_path / "python"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "module = sys.argv[2]\n"
        "if module == 'scripts.ci_cpu_quota':\n"
        "    print(1)\n"
        "elif module == 'scripts.ci_test_plugins':\n"
        "    os.execv(sys.executable, [sys.executable, '-m', module, os.environ['PLUGIN_WORKFLOW']])\n"
        "elif sys.argv[1] == '-c' or module == 'pytest':\n"
        "    Path(os.environ['PLUGIN_CAPTURE']).write_text(json.dumps({'args': sys.argv[3:], 'evidence': os.environ.get('CI_LEG_EVIDENCE')}))\n"
        "elif module != 'scripts.ci_proof_outcome':\n"
        "    raise SystemExit(2)\n"
    )
    binary.chmod(0o755)
    action = yaml.safe_load(ACTION.read_text())
    run = next(step["run"] for step in action["runs"]["steps"] if step.get("name") == "Run selected tests")
    result = subprocess.run(
        ["bash", "-e", "-c", run],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "TEST_PATHS": "tests/ci/test_pytest_plugins.py",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "RUNNER_TEMP": str(tmp_path),
            "PROOF_REPORT_DIR": str(tmp_path / "proof-reports"),
            "PLUGIN_WORKFLOW": str(source),
            "PLUGIN_CAPTURE": str(capture),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    captured = json.loads(capture.read_text())
    args = captured["args"]
    assert captured["evidence"] == str(tmp_path / "proof-reports" / "leg-evidence")
    assert [
        args[index + 1]
        for index, value in enumerate(args)
        if value == "-p" and args[index + 1] == "tests.ci_leg_evidence"
    ] == ["tests.ci_leg_evidence"]
    actual = [
        args[index + 1] for index, value in enumerate(args) if value == "-p" and args[index + 1].startswith("no:")
    ]
    assert actual == expected
    assert args[0] == "tests/ci/test_pytest_plugins.py"
    assert [arg for arg in args if arg.startswith("--timeout=")] == [f"--timeout={timeout}"]
    assert [arg for arg in args if arg.startswith("--timeout-method=")] == [f"--timeout-method={method}"]


@pytest.mark.feature("ci-pytest-plugin-parity")
def test_reader_tracks_the_full_command_without_coverage_options(tmp_path: Path) -> None:
    document = yaml.safe_load(WORKFLOW.read_text())
    step = next(step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")
    step["run"] = step["run"].replace("no:anyio", "no:changed_plugin")
    source = tmp_path / "test.yml"
    source.write_text(yaml.safe_dump(document))
    result = _read(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        *[token for plugin in _disables(step["run"]) for token in ("-p", plugin)],
        "--timeout=60",
        "--timeout-method=thread",
        "-p",
        "tests.ci_leg_evidence",
    ]
    assert "no:pytest_cov" not in result.stdout


@pytest.mark.feature("ci-pytest-plugin-parity")
@pytest.mark.parametrize("run", [None, "echo no pytest here", "python -m pytest tests/"])
def test_reader_refuses_missing_source_or_disables(tmp_path: Path, run: str | None) -> None:
    source = tmp_path / "test.yml"
    source.write_text(
        yaml.safe_dump({"jobs": {"unit": {"steps": [] if run is None else [{"id": "tests", "run": run}]}}})
    )
    result = _read(source)
    assert result.returncode != 0
    assert "plugin" in result.stderr.lower()


@pytest.mark.feature("ci-pytest-timeout-parity")
@pytest.mark.parametrize(
    "change",
    [
        ("-p tests.ci_leg_evidence", ""),
        ("-p tests.ci_leg_evidence", "-p tests.ci_leg_evidence -p tests.ci_leg_evidence"),
        ("--timeout=60", ""),
        ("--timeout-method=thread", ""),
        ("--timeout=60", "--timeout=60 --timeout=73"),
        ("--timeout-method=thread", "--timeout-method=thread --timeout-method=signal"),
    ],
)
def test_reader_refuses_missing_or_ambiguous_timeout(tmp_path: Path, change: tuple[str, str]) -> None:
    document = yaml.safe_load(WORKFLOW.read_text())
    step = next(step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")
    step["run"] = step["run"].replace(*change)
    source = tmp_path / "test.yml"
    source.write_text(yaml.safe_dump(document))
    result = _read(source)
    assert result.returncode != 0
    assert "timeout" in result.stderr.lower()


@pytest.mark.feature("ci-pytest-timeout-parity")
def test_reader_tracks_timeout_policy_changes(tmp_path: Path) -> None:
    document = yaml.safe_load(WORKFLOW.read_text())
    step = next(step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")
    step["run"] = (
        step["run"]
        .replace("--timeout=60", "--timeout=73")
        .replace("--timeout-method=thread", "--timeout-method=signal")
    )
    source = tmp_path / "test.yml"
    source.write_text(yaml.safe_dump(document))
    result = _read(source)
    assert result.returncode == 0, result.stderr
    assert [arg for arg in result.stdout.split() if arg.startswith("--timeout")] == [
        "--timeout=73",
        "--timeout-method=signal",
    ]


GATE_ENV = ("PYTEST_ADDOPTS", "DEP_INPUTS_DIR", "JS_COVERAGE_DIR", "NODE_OPTIONS")
NAMED = ["tests/ci/test_pytest_plugins.py", "tests/ci/test_proof_docker.py"]


def _gate_step(document: dict[str, Any]) -> dict[str, Any]:
    return next(step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests")


def _command(folder: Path, run: str, env: dict[str, str], workflow: Path) -> dict[str, Any]:
    folder.mkdir()
    binary = folder / "python"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "code, module = sys.argv[1:3]\n"
        "if module == 'scripts.ci_cpu_quota':\n"
        "    print(3)\n"
        "elif module == 'scripts.ci_test_plugins':\n"
        f"    os.execv(sys.executable, [sys.executable, '-m', module, *sys.argv[3:], {str(workflow)!r}])\n"
        "elif code == '-c' and 'pytest.main' in module:\n"
        f"    seen = {{name: os.environ.get(name) for name in {GATE_ENV!r}}}\n"
        "    Path(os.environ['CAPTURE']).write_text(json.dumps({'args': sys.argv[3:], 'env': seen}))\n"
        "elif code == '-c':\n"
        "    print(1)\n"
        "elif module != 'scripts.ci_proof_outcome':\n"
        "    raise SystemExit(2)\n"
    )
    binary.chmod(0o755)
    capture = folder / "capture.json"
    result = subprocess.run(
        ["bash", "-e", "-c", run],
        cwd=folder,
        env={
            "PATH": f"{folder}:/usr/bin:/bin",
            "PYTHONPATH": str(ROOT),
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_WORKSPACE": "/work/space",
            "GITHUB_OUTPUT": str(folder / "output"),
            "GITHUB_ENV": str(folder / "env"),
            "RUNNER_TEMP": str(folder),
            "CAPTURE": str(capture),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return {**(json.loads(capture.read_text()) if capture.exists() else {}), "printed": result.stdout}


def _gate_command(folder: Path, workflow: Path) -> dict[str, Any]:
    step = _gate_step(yaml.safe_load(workflow.read_text()))
    given = {name: re.search(r"format\('([^']*)', github\.workspace\)", step["env"][name]) for name in GATE_ENV}
    env = {name: found[1].replace("{0}", "/work/space") for name, found in given.items() if found}
    assert set(env) == set(GATE_ENV)
    return _command(folder, step["run"], {**env, "SHARD": "4/20"}, workflow)


def _proof_command(folder: Path, workflow: Path, options_step: str = "") -> dict[str, Any]:
    steps = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    env = {"TEST_PATHS": " ".join(NAMED), "PROOF_REPORT_DIR": str(folder / "reports")}
    if options_step:
        options = folder.with_name("options")
        step = next(step for step in steps if step.get("name") == options_step)
        _command(options, step["run"], {}, workflow)
        env |= dict(line.split("=", 1) for line in (options / "env").read_text().splitlines())
    run = next(step["run"] for step in steps if step.get("name") == "Run selected tests")
    return _command(folder, run, env, workflow)


def _planted(folder: Path, change: tuple[str, str]) -> Path:
    document = yaml.safe_load(WORKFLOW.read_text())
    step = _gate_step(document)
    if change[0]:
        assert change[0] in step["run"] + step["env"]["PYTEST_ADDOPTS"]
        step["run"] = step["run"].replace(*change)
        step["env"]["PYTEST_ADDOPTS"] = step["env"]["PYTEST_ADDOPTS"].replace(*change)
    workflow = folder / "test.yml"
    workflow.write_text(yaml.safe_dump(document))
    return workflow


@pytest.mark.feature("proof-runs-with-gate-options")
@pytest.mark.parametrize(
    "change",
    [
        ("", ""),
        ("--cov-context=test", "--cov-context=test --cov-branch"),
        ("--reruns 2", "--reruns 4"),
        ("-p tests.cpu_record", "-p tests.cpu_record -p tests.parity_sentinel"),
    ],
)
def test_a_proof_with_gate_options_runs_the_command_of_a_unit_part(tmp_path: Path, change: tuple[str, str]) -> None:
    workflow = _planted(tmp_path, change)
    gate = _gate_command(tmp_path / "gate", workflow)
    proof = _proof_command(tmp_path / "proof", workflow, "Take the options of a unit part of the full gate")
    shard = gate["args"].index("--shard")
    assert gate["args"][shard + 1] == "4/20"
    del gate["args"][shard : shard + 2]
    assert proof["env"] == gate["env"]
    assert "--cov=hooks" in proof["env"]["PYTEST_ADDOPTS"]
    assert (gate["args"][0], proof["args"][:2]) == ("tests/", NAMED)
    assert sorted(proof["args"][2:]) == sorted(gate["args"][1:])
    assert proof["args"][proof["args"].index("-n") + 1] == gate["args"][gate["args"].index("-n") + 1] == "3"
    assert f"Options of the unit part: {proof['env']['PYTEST_ADDOPTS']} " in proof["printed"]


@pytest.mark.feature("proof-runs-with-gate-options")
def test_a_proof_without_gate_options_runs_the_command_it_always_ran(tmp_path: Path) -> None:
    proof = _proof_command(tmp_path / "proof", WORKFLOW)
    plugins = _read(WORKFLOW).stdout.split()
    workers = ["-v", "-n", "3", "--dist", "loadgroup", "-p", "tests.flake_ledger"]
    assert proof["args"] == [*NAMED, *workers, *plugins, "--tb=short"]
    assert set(proof["env"].values()) == {None}
    assert "unit part" not in proof["printed"]


COVERAGE_STEP = "Measure every test of the dev head for the optional coverage proof"


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize(
    "change",
    [
        ("", ""),
        ("--cov-context=test", "--cov-context=test --cov-branch"),
        ("--reruns 2", "--reruns 4"),
        ("--timeout=60", "--timeout=73"),
        ("-p no:anyio", "-p no:parity_sentinel"),
    ],
)
def test_the_coverage_loss_proof_takes_its_options_from_the_gate(tmp_path: Path, change: tuple[str, str]) -> None:
    workflow = _planted(tmp_path, change)
    gate = _gate_command(tmp_path / "gate", workflow)
    proof = _proof_command(tmp_path / "proof", workflow, COVERAGE_STEP)
    reruns = gate["args"].index("--reruns")
    options = [gate["env"]["PYTEST_ADDOPTS"], *gate["args"][reruns : reruns + 2]]
    assert proof["env"] == {**gate["env"], "PYTEST_ADDOPTS": " ".join(options)}
    assert proof["args"] == _proof_command(tmp_path / "plain", workflow)["args"]
    assert change[1] in " ".join([*options, *proof["args"]])


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_coverage_loss_proof_refuses_a_gate_without_a_rerun_count(tmp_path: Path) -> None:
    workflow = _planted(tmp_path, ("--reruns 2 ", ""))
    with pytest.raises(AssertionError, match="names no rerun count"):
        _proof_command(tmp_path / "proof", workflow, COVERAGE_STEP)


@pytest.mark.feature("proof-runs-with-gate-options")
def test_gate_options_is_an_input_that_is_off_and_reaches_only_a_tests_proof() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    given = workflow[True]["workflow_dispatch"]["inputs"]["gate_options"]
    assert (given["type"], given["required"], given["default"]) == ("boolean", False, False)
    conditions = [
        step["if"]
        for step in yaml.safe_load(ACTION.read_text())["runs"]["steps"]
        if "gate_options" in str(step.get("if", ""))
    ]
    assert conditions == ["github.event.inputs.proof == 'tests' && github.event.inputs.gate_options == 'true'"]


@pytest.mark.feature("proof-runs-with-gate-options")
@pytest.mark.parametrize(
    ("flag", "change"),
    [
        ("--gate", ("--dist loadgroup", "")),
        ("--gate", ("--reruns 2", '--reruns "$RERUNS"')),
        ("--gate", ('--shard "$SHARD"', "")),
        ("--gate-env", ("format('--cov=hooks", "join('--cov=hooks")),
    ],
)
def test_the_reader_refuses_a_gate_command_it_cannot_carry_over(
    tmp_path: Path, flag: str, change: tuple[str, str]
) -> None:
    text = json.dumps(yaml.safe_load(WORKFLOW.read_text()), default=str)
    old, new = (json.dumps(part)[1:-1] for part in change)
    assert old in text
    workflow = tmp_path / "test.yml"
    workflow.write_text(text.replace(old, new))
    result = subprocess.run(
        [sys.executable, "-m", "scripts.ci_test_plugins", flag, str(workflow)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "full pytest command" in result.stderr
