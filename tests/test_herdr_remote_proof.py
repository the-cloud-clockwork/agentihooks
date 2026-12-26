import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts import herdr_policy

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests/integration/herdr_remote/run_remote_proof.sh"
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
