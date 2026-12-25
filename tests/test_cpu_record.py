import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.unit

SAMPLE = """import subprocess
import sys
import time
from pathlib import Path

BURN = "import time\\nstart = time.process_time()\\nwhile time.process_time() - start < 0.3:\\n    pass\\n"


def _burn(seconds):
    start = time.process_time()
    while time.process_time() - start < seconds:
        pass


def test_burns():
    _burn(0.3)


def test_child_burns():
    subprocess.run([sys.executable, "-c", BURN], check=True)


def test_sleeps():
    time.sleep(0.3)


def test_retried():
    _burn(0.2)
    marker = Path(__file__).with_name("retried")
    if not marker.exists():
        marker.write_text("")
        raise AssertionError("first attempt")
"""


def _env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_"))}
    return {**env, "PYTHONPATH": str(ROOT)}


@pytest.mark.feature("queue-leg-live-evidence")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_each_attempt_records_its_own_and_its_childrens_cpu_seconds(tmp_path: Path, workers: str) -> None:
    (tmp_path / "test_sample.py").write_text(SAMPLE)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.cpu_record", "-p", "no:cacheprovider", "-n", workers]
        + ["--reruns", "1", "--cpu-path", "cpu.jsonl", "test_sample.py"],
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert [path.name for path in tmp_path.glob("cpu*")] == ["cpu.jsonl"]
    spent: dict[str, list[float]] = {}
    for line in (tmp_path / "cpu.jsonl").read_text().splitlines():
        row = json.loads(line)
        spent.setdefault(row["nodeid"].split("::")[1], []).append(row["cpu_seconds"])
    assert {name: len(attempts) for name, attempts in spent.items()} == {
        "test_burns": 1,
        "test_child_burns": 1,
        "test_sleeps": 1,
        "test_retried": 2,
    }
    assert spent["test_burns"][0] >= 0.3
    assert spent["test_child_burns"][0] >= 0.3
    assert min(spent["test_retried"]) >= 0.2
    assert spent["test_sleeps"][0] < 0.15


@pytest.mark.feature("queue-leg-live-evidence")
def test_a_run_without_a_cpu_path_writes_no_cpu_file(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text("def test_passes():\n    pass\n")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.cpu_record", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert list(tmp_path.glob("*.json*")) == []


@pytest.mark.feature("measured-test-time-bound")
@pytest.mark.parametrize("workers", ["0", "2"])
@pytest.mark.parametrize("option", [[], ["--timeout=60"]])
def test_each_record_carries_the_limit_the_test_ran_under(tmp_path: Path, workers: str, option: list[str]) -> None:
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n"
        "def test_plain(): pass\n"
        "@pytest.mark.timeout(180)\n"
        "def test_own(): pass\n"
        "@pytest.mark.timeout(timeout=90)\n"
        "def test_named(): pass\n"
    )
    plugins = ["-p", "tests.cpu_record", "-p", "no:cacheprovider"]
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *plugins, *option, "-n", workers, "--cpu-path", "cpu.jsonl", "."],
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    rows = [json.loads(line) for line in (tmp_path / "cpu.jsonl").read_text().splitlines()]
    assert {row["nodeid"].split("::")[1]: row["limit"] for row in rows} == {
        "test_plain": 60 if option else None,
        "test_own": 180,
        "test_named": 90,
    }


@pytest.mark.feature("queue-leg-live-evidence")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_completed_duration_and_cpu_records_survive_a_killed_session(tmp_path: Path, workers: str) -> None:
    import signal
    import time

    (tmp_path / "test_live.py").write_text(
        "import time\n"
        "def test_done():\n"
        "    start = time.process_time()\n"
        "    while time.process_time() - start < 0.03: pass\n"
        "def test_wait():\n"
        "    time.sleep(90)\n"
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "tests.cpu_record",
            "-n",
            workers,
            "--cpu-path",
            "cpu.jsonl",
            "test_live.py",
        ],
        cwd=tmp_path,
        env=_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    records = tmp_path / "cpu.jsonl"
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (records.exists() and records.read_text().endswith("\n")):
            time.sleep(0.05)
        assert records.exists(), "completed tests must be persisted before pytest_sessionfinish"
        assert process.poll() is None
    finally:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    rows = [json.loads(line) for line in records.read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["nodeid"] == "test_live.py::test_done"
    assert rows[0]["cpu_seconds"] >= 0.03
    assert rows[0]["seconds"] >= 0.03
