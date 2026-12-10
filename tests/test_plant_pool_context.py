import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

BODIES = {
    "pool-fork": (
        "import concurrent.futures, multiprocessing, time\n"
        "def test_hang():\n"
        "    context = multiprocessing.get_context('fork')\n"
        "    with concurrent.futures.ProcessPoolExecutor(1, mp_context=context) as pool:\n"
        "        pool.submit(time.sleep, 90)\n"
    ),
    "pool-spawn": (
        "import concurrent.futures, multiprocessing, time\n"
        "def test_hang():\n"
        "    context = multiprocessing.get_context('spawn')\n"
        "    with concurrent.futures.ProcessPoolExecutor(1, mp_context=context) as pool:\n"
        "        pool.submit(time.sleep, 90)\n"
    ),
    "pool-forkserver": (
        "import concurrent.futures, multiprocessing, time\n"
        "def test_hang():\n"
        "    context = multiprocessing.get_context('forkserver')\n"
        "    with concurrent.futures.ProcessPoolExecutor(1, mp_context=context) as pool:\n"
        "        pool.submit(time.sleep, 90)\n"
    ),
    "bare-fork": (
        "import os, time\n"
        "def test_hang():\n"
        "    pid = os.fork()\n"
        "    if pid == 0:\n"
        "        time.sleep(90)\n"
        "        os._exit(0)\n"
        "    os.waitpid(pid, 0)\n"
    ),
    "popen": (
        "import subprocess, sys\n"
        "def test_hang():\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)']).wait()\n"
    ),
}
MEASURE = r"""
import concurrent.futures, functools, json, multiprocessing, os, time
from pathlib import Path


def test_measure_seconds():
    from scripts import size_limits

    context = multiprocessing.get_context(os.environ["PLANT_CONTEXT"])
    size_limits.ProcessPoolExecutor = functools.partial(concurrent.futures.ProcessPoolExecutor, mp_context=context)
    seconds = []
    for _ in range(3):
        start = time.perf_counter()
        size_limits.measure(Path(os.environ["PLANT_ROOT"]))
        seconds.append(round(time.perf_counter() - start, 2))
    Path(os.environ["PLANT_OUT"]).write_text(json.dumps({"cpus": os.cpu_count(), "seconds": seconds}))
"""

LEG = [
    "-p",
    "tests.pass_record",
    "-p",
    "tests.flake_ledger",
    "--tb=short",
    "--timeout-method=thread",
    "-o",
    "faulthandler_timeout=5",
    "-p",
    "tests.cpu_record",
    "--cpu-path",
    "cpu.json",
    "-p",
    "tests.ci_leg_evidence",
    "-p",
    "no:anyio",
]


def run(tmp_path: Path, source: str, timeout: int, extra: dict[str, str]) -> dict[str, object]:
    (tmp_path / "test_hang.py").write_text(source)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_LEG_", "DEP_INPUTS"))
    }
    env.update(PYTHONPATH=str(ROOT), CI_LEG_EVIDENCE=str(tmp_path / "evidence"), **extra)
    command = [sys.executable, "-m", "pytest", "-v", "-n", "1", f"--timeout={timeout}", *LEG, "test_hang.py"]
    start = time.monotonic()
    process = subprocess.Popen(
        command, cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
    )
    try:
        output, _ = process.communicate(timeout=200)
        escaped = False
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        output, _ = process.communicate()
        escaped = True
    text = output.decode(errors="replace")
    return {
        "seconds": round(time.monotonic() - start, 1),
        "rc": process.returncode,
        "escaped": escaped,
        "crashed": "crashed" in text,
        "tail": text[-600:],
    }


@pytest.mark.parametrize("body", sorted(BODIES))
def test_plant_per_test_timeout_ends_a_child_hang(tmp_path: Path, body: str) -> None:
    result = run(tmp_path, BODIES[body], 10, {})
    pytest.fail(json.dumps({"body": body, **result}, indent=1))


@pytest.mark.parametrize("context", ["fork", "spawn", "forkserver"])
def test_plant_measure_seconds_by_context(tmp_path: Path, context: str) -> None:
    out = tmp_path / "measure.json"
    result = run(tmp_path, MEASURE, 170, {"PLANT_ROOT": str(ROOT), "PLANT_OUT": str(out), "PLANT_CONTEXT": context})
    result["measure"] = out.read_text() if out.is_file() else "missing"
    pytest.fail(json.dumps({"context": context, **result}, indent=1))
