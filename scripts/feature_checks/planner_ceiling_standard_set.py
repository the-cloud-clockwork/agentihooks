"""Live check that the runner ceiling script reads the chart of the standard runner set: in a new process a made up
planner at that set's cap passes and one above it is named as a problem. No network and no cluster."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
CAP = 65
PLANNER = "scripts/ci_mutation/plan.py"
CHART = "k8s/charts/arc-runners-oss/values-oss.yaml"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _graded(folder: Path, runners: int) -> tuple[int, str]:
    agentihooks, antoncore = folder / "agentihooks", folder / "antoncore"
    _write(agentihooks / PLANNER, f"BATCH_RUNNERS = {runners}\n")
    _write(antoncore / CHART, f"gha-runner-scale-set:\n  maxRunners: {CAP}\n")
    command = [sys.executable, "-m", "scripts.ci_batch_runner_ceiling"]
    command += ["--agentihooks", str(agentihooks), "--antoncore", str(antoncore)]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=SECONDS)
    return done.returncode, done.stdout


def holds() -> bool:
    """Whether a planner at the cap passes and one above it is named with the chart and both numbers."""
    with TemporaryDirectory() as name:
        at_cap, _ = _graded(Path(name), CAP)
        above, said = _graded(Path(name), CAP + 1)
    named = said.startswith("::error::") and all(part in said for part in (f"is {CAP + 1} ", CHART, f"is {CAP};"))
    return at_cap == 0 and above == 1 and named
