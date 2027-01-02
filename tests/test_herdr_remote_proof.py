import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import herdr_policy

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests/integration/herdr_remote/run_remote_proof.sh"
IMAGE_RUN = ROOT / "tests/integration/herdr_remote/run_in_worker_image.sh"
KEY_STEP_REACHED = 97


def _command(path: Path, body: str) -> Path:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)
    return path


def _run(tmp_path: Path, checksum: str | None = None) -> tuple[subprocess.CompletedProcess[str], Path]:
    commands = tmp_path / "commands"
    commands.mkdir()
    calls = tmp_path / "calls"
    calls.touch()
    program = _command(tmp_path / "herdr-under-proof", f'echo herdr >> "{calls}"')
    _command(commands / "ssh-keygen", f'echo ssh-keygen >> "{calls}"\nexit {KEY_STEP_REACHED}')
    if checksum:
        _command(commands / "sha256sum", f'printf "%s  %s\\n" {checksum} "$1"')
    done = subprocess.run(
        ["bash", str(SCRIPT), str(tmp_path / "work")],
        cwd=ROOT,
        env=os.environ | {"PATH": f"{commands}:{os.environ['PATH']}", "HERDR_PROOF_BINARY": str(program)},
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    return done, calls


def _checksum_rows(tmp_path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (tmp_path / "work/results.jsonl").read_text().splitlines()]


@pytest.mark.feature("herdr-host-policy")
def test_the_remote_proof_accepts_the_program_of_the_shared_pin(tmp_path: Path) -> None:
    pinned = herdr_policy.load()["artifact"]["sha256"]
    done, calls = _run(tmp_path, checksum=pinned)
    assert done.returncode == KEY_STEP_REACHED, done.stderr
    assert _checksum_rows(tmp_path) == [
        {"step": "binary_checksum", "exit": 0, "output": f"pinned={pinned} actual={pinned}"}
    ]
    assert calls.read_text() == "ssh-keygen\n"


@pytest.mark.feature("herdr-host-policy")
def test_the_remote_proof_refuses_another_program_before_anything_starts(tmp_path: Path) -> None:
    pinned = herdr_policy.load()["artifact"]["sha256"]
    done, calls = _run(tmp_path)
    actual = hashlib.sha256((tmp_path / "herdr-under-proof").read_bytes()).hexdigest()
    assert done.returncode == 1
    assert done.stderr == "herdr binary is not the pinned build\n"
    assert _checksum_rows(tmp_path) == [
        {"step": "binary_checksum", "exit": 1, "output": f"pinned={pinned} actual={actual}"}
    ]
    assert calls.read_text() == ""
    assert not (tmp_path / "work/bin/herdr").exists()


KEYS = 'while [[ $# -gt 0 ]]; do [[ $1 == -f ]] && key=$2; shift; done\necho key > "$key"\necho "ssh-ed25519 AAAA proof" > "$key.pub"'


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(
    ("sshd", "reason"),
    [
        ('echo "no host key" >&2\nexit 3', "ended with exit 3 before it listened"),
        ('echo "no host key" >&2\nexec sleep 60', "did not listen"),
        ('echo "Server listening, no host key" >&2\nexec sleep 60', "ssh ended with exit "),
    ],
    ids=["ends", "never-listens", "refuses"],
)
def test_the_remote_proof_stops_with_the_reason_when_its_login_fails(tmp_path: Path, sshd: str, reason: str) -> None:
    commands = tmp_path / "commands"
    commands.mkdir()
    pinned = herdr_policy.load()["artifact"]["sha256"]
    program = _command(tmp_path / "herdr-under-proof", f'echo herdr >> "{tmp_path}/herdr-calls"')
    _command(commands / "sha256sum", f'printf "%s  %s\\n" {pinned} "$1"')
    _command(commands / "ssh-keygen", KEYS)
    done = subprocess.run(
        ["bash", str(SCRIPT), str(tmp_path / "work")],
        cwd=ROOT,
        env=os.environ
        | {
            "PATH": f"{commands}:{os.environ['PATH']}",
            "HERDR_PROOF_BINARY": str(program),
            "HERDR_PROOF_SSHD": str(_command(tmp_path / "sshd", sshd)),
        },
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=50,
    )
    assert done.returncode == 1, done.stderr
    assert "the private remote login failed: " in done.stderr
    assert reason in done.stderr
    assert "no host key" in done.stderr
    row = _checksum_rows(tmp_path)[-1]
    assert (row["step"], row["exit"]) == ("remote_login", 1)
    assert not (tmp_path / "herdr-calls").exists()


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(
    ("green", "broken", "passes"),
    [
        ("exit 0", 'echo "the private remote login failed: refused" >&2; exit 1', True),
        ("exit 1", 'echo "the private remote login failed: refused" >&2; exit 1', False),
        ("exit 0", "exit 0", False),
        ("exit 0", 'echo "another failure" >&2; exit 1', False),
        ("exit 0", 'echo "the private remote login failed: refused" >&2; exit 124', False),
    ],
    ids=["both-hold", "proof-red", "broken-login-green", "no-message", "too-slow"],
)
def test_the_image_run_needs_a_green_proof_and_a_named_login_failure(
    tmp_path: Path, green: str, broken: str, passes: bool
) -> None:
    commands = tmp_path / "commands"
    commands.mkdir()
    _command(
        commands / "docker",
        f'echo "$*" >> "{tmp_path}/calls"\nif [[ "$*" == *HERDR_PROOF_SSHD* ]]; then {broken}; else {green}; fi',
    )
    done = subprocess.run(
        ["bash", str(IMAGE_RUN), "worker:proven", str(tmp_path / "out")],
        cwd=ROOT,
        env=os.environ | {"PATH": f"{commands}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
    )
    assert (done.returncode == 0) is passes, done.stdout + done.stderr
    calls = (tmp_path / "calls").read_text()
    assert "worker:proven" in calls
    assert "run_remote_proof.sh" in calls


@pytest.mark.feature("herdr-host-policy")
def test_the_remote_proof_drives_the_hive_helper_on_the_real_program() -> None:
    steps = [line for line in SCRIPT.read_text().splitlines() if line.startswith("step hive_helper 0 ")]
    assert len(steps) == 1
    assert (SCRIPT.parent / "hive_helper_proof.py").is_file()


@pytest.mark.feature("herdr-host-policy")
def test_the_worker_image_job_runs_the_remote_proof_before_the_image_is_removed() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/swarm-node-smoke.yml").read_text())
    steps = workflow["jobs"]["worker-image"]["steps"]
    [proof] = [step for step in steps if IMAGE_RUN.name in step.get("run", "")]
    [health] = [step for step in steps if "run_health_proof.sh" in step.get("run", "")]
    assert steps.index(proof) < steps.index(health)
    assert proof["if"] == health["if"]
    assert proof["env"] == {"WORKER_IMAGE": "${{ env.WORKER_PROVEN_IMAGE }}"}
    assert not proof.get("continue-on-error", False)
