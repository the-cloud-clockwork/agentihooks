from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.ci_lab.gate_required_cases import load

ROOT = Path(__file__).resolve().parents[1]
GATES = ("lint", "type-gate", "test-count")
HEAD = "3867a0bd7d5d1111eb278aaa38859a1bd3fca5d7"
REPOSITORY = "the-cloud-clockwork/agentihooks"
APP = "tcc-main-ci"


def _checks(state: str) -> list[dict[str, Any]]:
    return [
        {
            "id": index,
            "name": f"lab/{gate}",
            "head_sha": HEAD,
            "status": "in_progress" if state == "pending" else "completed",
            "conclusion": "failure" if state == "failure" else "success",
            "app": {"slug": "another-app" if state == "foreign" else APP},
        }
        for index, gate in enumerate(GATES, 1)
        if state != "missing"
    ]


def _run_gate(
    tmp_path: Path,
    captured: str,
    current: str,
    failed_job: str = "",
) -> tuple[subprocess.CompletedProcess[str], Path]:
    base = copy.deepcopy(load()["bases"]["pull_request"])
    needs = base["needs"]
    authority = json.dumps(dict.fromkeys(GATES, True))
    needs["lab-verdict"]["outputs"] = {
        "authoritative": authority,
        **{f"lab_{gate}": captured for gate in GATES},
    }
    for gate in GATES:
        needs[gate]["result"] = "skipped"
    if failed_job:
        needs[failed_job]["result"] = "failure"
    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps({"check_runs": _checks(current)}))
    calls = tmp_path / "calls.jsonl"
    executable = tmp_path / "gh"
    executable.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" "$*" >> "$LAB_CALLS"\ncat "$LAB_CHECKS"\n'
    )
    executable.chmod(0o755)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"head": {"sha": HEAD}}}))
    workflow: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["gate-required"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == "Require every gate to succeed")
    environment = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "NEEDS": json.dumps(needs),
        "EVENT": "pull_request",
        "MUTATION": base["flags"]["mutation"],
        "INLINE": base["flags"]["inline"],
        "KIND": base["flags"]["kind"],
        "REUSED": base["flags"]["reused"],
        "AUTHORITATIVE": authority,
        "REPOSITORY": REPOSITORY,
        "HEAD_SHA": HEAD,
        "HEAD": HEAD,
        "APP": APP,
        "LAB_APP": APP,
        "AGENTIHOOKS_LAB_APP": APP,
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SHA": "f" * 40,
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_WORKSPACE": str(ROOT),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "LAB_CALLS": str(calls),
        "LAB_CHECKS": str(checks),
    }
    refresh = next((step for step in steps if step.get("id") == "current-lab-verdict"), None)
    if refresh is not None and needs["lab-verdict"]["result"] == "success":
        refreshed = subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", refresh["run"]],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if refreshed.returncode:
            return refreshed, calls
        key, value = Path(environment["GITHUB_OUTPUT"]).read_text().rstrip("\n").split("=", 1)
        assert key == "needs"
        environment["NEEDS"] = value
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done, calls


@pytest.mark.feature("required-gate-current-lab-verdicts")
def test_required_gate_uses_late_green_checks_after_the_reader_timed_out(tmp_path: Path) -> None:
    done, calls = _run_gate(tmp_path, "failure", "success")
    assert done.returncode == 0, done.stdout + done.stderr
    requests = calls.read_text().splitlines()
    assert requests
    assert all(f"repos/{REPOSITORY}/commits/{HEAD}/check-runs" in request for request in requests)


@pytest.mark.feature("required-gate-current-lab-verdicts")
@pytest.mark.parametrize("current", ["failure", "missing", "pending", "foreign"])
def test_required_gate_refuses_current_checks_despite_captured_success(tmp_path: Path, current: str) -> None:
    done, _ = _run_gate(tmp_path, "success", current)
    assert done.returncode != 0, done.stdout + done.stderr


@pytest.mark.feature("required-gate-current-lab-verdicts")
@pytest.mark.parametrize("failed_job", ["lab-verdict", "docs"])
def test_current_green_checks_preserve_other_gate_failures(tmp_path: Path, failed_job: str) -> None:
    done, _ = _run_gate(tmp_path, "success", "success", failed_job)
    assert done.returncode != 0, done.stdout + done.stderr
