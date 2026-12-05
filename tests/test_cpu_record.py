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


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
@pytest.mark.parametrize("workers", ["0", "2"])
def test_each_test_records_its_own_and_its_childrens_cpu_seconds_summed_over_reruns(
    tmp_path: Path, workers: str
) -> None:
    (tmp_path / "test_sample.py").write_text(SAMPLE)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.cpu_record", "-p", "no:cacheprovider", "-n", workers]
        + ["--reruns", "1", "--cpu-path", "cpu.json", "test_sample.py"],
        cwd=tmp_path,
        env=_env(),
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    spent = json.loads((tmp_path / "cpu.json").read_text())
    names = ("test_burns", "test_child_burns", "test_sleeps", "test_retried")
    assert set(spent) == {f"test_sample.py::{name}" for name in names}
    assert spent["test_sample.py::test_burns"] >= 0.3
    assert spent["test_sample.py::test_child_burns"] >= 0.3
    assert spent["test_sample.py::test_retried"] >= 0.4
    assert spent["test_sample.py::test_sleeps"] < 0.15


@pytest.mark.feature("queue-shards-balance-cpu-seconds")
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
    assert list(tmp_path.glob("*.json")) == []
