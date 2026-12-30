from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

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
