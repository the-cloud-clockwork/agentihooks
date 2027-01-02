import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

STEP = "Measure every test of the dev head for the optional coverage proof"
PLANTS = (("--cov-context=test", "--cov-context=planted"), ("--reruns 2", "--reruns 7"))


def _options(source: Path, command: str, gate: str) -> str:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        workflow = root / "test.yml"
        workflow.write_text(gate)
        binary = root / "python"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            f"os.execv(sys.executable, [sys.executable, *sys.argv[1:], {str(workflow)!r}])\n"
        )
        binary.chmod(0o755)
        written = root / "env"
        subprocess.run(
            ["bash", "-e", "-c", command],
            cwd=source,
            env={
                "PATH": f"{root}:/usr/bin:/bin",
                "PYTHONPATH": str(source),
                "GITHUB_ENV": str(written),
                "GITHUB_WORKSPACE": directory,
            },
            capture_output=True,
            check=True,
            timeout=10,
        )
        lines = [line for line in written.read_text().splitlines() if line.startswith("PYTEST_ADDOPTS=")]
        return lines[-1]


def check() -> bool:
    """A changed option of the full gate reaches the coverage loss proof, which keeps no copy of its own."""
    from scripts.swarm import fresh_proof

    source = fresh_proof.SOURCE
    try:
        gate = (source / ".github/workflows/test.yml").read_text()
        action = yaml.safe_load((source / ".github/jobs/proofs/focused-tests/action.yml").read_text())
        command = next(step["run"] for step in action["runs"]["steps"] if step.get("name") == STEP)
        today = _options(source, command, gate)
        for old, new in PLANTS:
            gate = gate.replace(old, new)
        planted = _options(source, command, gate)
        return all(old in today and new in planted and old not in planted for old, new in PLANTS)
    except (OSError, KeyError, TypeError, IndexError, StopIteration, subprocess.SubprocessError, yaml.YAMLError):
        return False
