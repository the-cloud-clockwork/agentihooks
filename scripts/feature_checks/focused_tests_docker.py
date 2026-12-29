import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml


def check() -> bool:
    from scripts.swarm import fresh_proof

    source = fresh_proof.SOURCE
    try:
        action = yaml.safe_load((source / ".github/jobs/proofs/focused-tests/action.yml").read_text())
        steps = action["runs"]["steps"]
        index, guard = next(
            (index, step)
            for index, step in enumerate(steps)
            if step.get("name") == "Refuse Docker tests before installation"
        )
        command = shlex.split(guard["run"])
        if guard.get("continue-on-error", False) is not False:
            return False
        if guard.get("if") != "github.event.inputs.proof == 'tests'" or command != [
            "python",
            "-m",
            "scripts.ci_proof_legs",
            "docker",
        ]:
            return False
        for name in ("Set up uv", "Install dependencies"):
            if index >= next(index for index, step in enumerate(steps) if step.get("name") == name):
                return False
        docker = "tests/docker.py::test_docker"
        plain = "tests/plain.py::test_plain"
        with TemporaryDirectory(prefix="focused-docker-check-") as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "tests/docker.py").write_text("import pytest\n@pytest.mark.docker\ndef test_docker(): pass\n")
            (root / "tests/plain.py").write_text("def test_plain(): pass\n")
            environ = {**os.environ, "PYTHONPATH": str(source), "GITHUB_REF_NAME": "session-check"}
            refused = subprocess.run(
                [sys.executable, *command[1:]],
                cwd=root,
                env={**environ, "TEST_PATHS": f"{plain} {docker}"},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            lines = refused.stdout.strip().splitlines()
            expected = [
                "gh",
                "workflow",
                "run",
                "proofs.yml",
                "--ref",
                "session-check",
                "-f",
                "proof=tests-docker",
                "-f",
                f"tests={docker}",
            ]
            if (
                refused.returncode != 1
                or len(lines) < 2
                or not any(line.startswith("::error::") and docker in line for line in lines[:-1])
                or plain in refused.stdout
                or shlex.split(lines[-1]) != expected
            ):
                return False
            admitted = subprocess.run(
                [sys.executable, *command[1:]],
                cwd=root,
                env={**environ, "TEST_PATHS": plain},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return admitted.returncode == 0 and not admitted.stdout.strip()
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError, yaml.YAMLError):
        return False
