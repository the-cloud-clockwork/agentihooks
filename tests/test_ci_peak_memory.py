import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests import mutation_run

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
PEAK = ROOT / ".github/scripts/peak_memory.py"
ALLOCATE = "import sys; block = bytearray(160 * 1024 * 1024); block[::4096] = b'x' * len(block[::4096]); sys.exit(3)"


def _run(tmp_path: Path, *command: str) -> subprocess.CompletedProcess[str]:
    summary = tmp_path / "summary.md"
    env = {"PATH": "/usr/bin:/bin", "PEAK_MEMORY_DIR": str(tmp_path / "peak"), "GITHUB_STEP_SUMMARY": str(summary)}
    return subprocess.run([sys.executable, str(PEAK), *command], env=env, capture_output=True, text=True, check=False)


def test_records_the_peak_of_the_command_and_keeps_its_status(tmp_path: Path) -> None:
    done = _run(tmp_path, "select", "--", sys.executable, "-c", ALLOCATE)
    assert done.returncode == 3
    entry = json.loads((tmp_path / "peak/select.json").read_text())
    assert entry["label"] == "select"
    assert entry["exit"] == 3
    assert entry["peak_rss_kib"] >= 160 * 1024
    assert entry["peak_rss_mib"] == round(entry["peak_rss_kib"] / 1024, 1)
    line = f"Peak resident memory of select: {entry['peak_rss_mib']} MiB"
    assert (tmp_path / "summary.md").read_text() == line + "\n"
    assert done.stderr.strip() == line
    assert done.stdout == ""


def test_passes_the_command_output_through(tmp_path: Path) -> None:
    done = _run(tmp_path, "plan", "--", sys.executable, "-c", "print('scope=selected')")
    assert done.returncode == 0
    assert done.stdout == "scope=selected\n"


def test_a_signalled_command_exits_as_the_shell_reports_it(tmp_path: Path) -> None:
    done = _run(
        tmp_path, "killed", "--", sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    )
    assert done.returncode == 137
    assert json.loads((tmp_path / "peak/killed.json").read_text())["exit"] == 137


@pytest.mark.parametrize(("sent", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_a_cancelled_step_forwards_the_signal_and_still_records(tmp_path: Path, sent: int, status: int) -> None:
    ready = tmp_path / "ready"
    child = f"import pathlib, time; pathlib.Path({str(ready)!r}).touch(); time.sleep(60)"
    env = {"PATH": "/usr/bin:/bin", "PEAK_MEMORY_DIR": str(tmp_path / "peak")}
    wrapper = subprocess.Popen([sys.executable, str(PEAK), "cancelled", "--", sys.executable, "-c", child], env=env)
    deadline = time.monotonic() + 30
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    wrapper.send_signal(sent)
    assert wrapper.wait(timeout=30) == status
    assert json.loads((tmp_path / "peak/cancelled.json").read_text())["exit"] == status


@pytest.mark.parametrize("arguments", [[], ["select"], ["select", "true"], ["select", "--"]])
def test_refuses_a_call_without_label_and_command(tmp_path: Path, arguments: list[str]) -> None:
    done = _run(tmp_path, *arguments)
    assert done.returncode == 2
    assert not (tmp_path / "peak").exists()


def test_the_mutation_plan_step_is_measured_by_the_helper_of_the_workflow_revision() -> None:
    steps = mutation_run.jobs()["mutation-plan"]["steps"]
    names = [entry.get("name") for entry in steps]
    measured = steps[names.index("Size mutation shards from stored timings")]
    assert '-I "$RUNNER_TEMP/workflow/.github/scripts/peak_memory.py" mutation-plan --' in measured["run"]
    assert "$GITHUB_WORKSPACE/.github/scripts/peak_memory.py" not in measured["run"]
    assert "if" not in measured
    extract = names.index("Take the helper scripts from the workflow revision")
    assert extract < names.index(measured["name"])
    assert "if" not in steps[extract]
