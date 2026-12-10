import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

POOL = (
    "import concurrent.futures, time\n"
    "def test_hang():\n"
    "    with concurrent.futures.ProcessPoolExecutor(1) as pool:\n"
    "        pool.submit(time.sleep, 90)\n"
)
EVENT = "import threading\ndef test_hang():\n    threading.Event().wait(90)\n"
MEASURE = r"""
import faulthandler, logging, os, signal, sys, threading, time
from pathlib import Path

ROOT = Path(os.environ["PLANT_ROOT"])
OUT = Path(os.environ["PLANT_OUT"])
PROC = Path("/" + "proc")


def noise(kind):
    log = logging.getLogger("plant")
    log.addHandler(logging.StreamHandler(sys.stderr))
    n = 0
    while True:
        n += 1
        if kind == "stderr":
            print("noise", n, file=sys.stderr)
        elif kind == "stdout":
            print("noise", n)
        elif kind == "log":
            log.warning("noise %s", n)
        else:
            (ROOT / "pyproject.toml").is_file()
            open(ROOT / "pyproject.toml").close()


def children(pid):
    found = []
    for task in (PROC / str(pid) / "task").iterdir():
        try:
            found += [int(c) for c in (task / "children").read_text().split()]
        except OSError:
            pass
    return found


def report(stuck):
    lines = [f"stuck iteration {stuck}"]
    for child in children(os.getpid()):
        for name in ("status", "wchan", "syscall", "stack"):
            try:
                text = (PROC / str(child) / name).read_text()
            except OSError as error:
                text = repr(error)
            if name == "status":
                text = " ".join(l for l in text.splitlines() if l.startswith(("State", "Threads", "SigBlk")))
            lines.append(f"child {child} {name}: {text.strip()}")
        os.kill(child, signal.SIGUSR1)
    time.sleep(3)
    lines.append((OUT.parent / "child-stacks.txt").read_text())
    OUT.write_text("\n".join(lines))
    os._exit(3)


def test_measure_many_times():
    from scripts import size_limits

    faulthandler.register(signal.SIGUSR1, file=open(OUT.parent / "child-stacks.txt", "a"), all_threads=True)
    for kind in ("stderr", "stdout", "log", "stat"):
        threading.Thread(target=noise, args=(kind,), daemon=True).start()
    for iteration in range(int(os.environ["PLANT_ROUNDS"])):
        timer = threading.Timer(40, report, (iteration,))
        timer.daemon = True
        timer.start()
        size_limits.measure(ROOT)
        timer.cancel()
    OUT.write_text(f"no hang in {os.cpu_count()} cpus")
"""

LEG = [
    "-p",
    "tests.pass_record",
    "-p",
    "tests.flake_ledger",
    "--reruns",
    "2",
    "--tb=short",
    "--timeout=10",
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
COV = [
    "--cov=hooks",
    "--cov=scripts",
    "--cov-report=",
    f"--cov-config={ROOT}/.github/coverage/coverage.ini",
    "--cov-context=test",
]


def run(tmp_path: Path, source: str, cov: bool, dep: bool, extra: dict[str, str]) -> dict[str, object]:
    (tmp_path / "test_hang.py").write_text(source)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_", "PYTEST_", "CI_LEG_", "DEP_INPUTS"))
    }
    env.update(PYTHONPATH=str(ROOT), CI_LEG_EVIDENCE=str(tmp_path / "evidence"), **extra)
    addopts = (COV if cov else []) + (["-p", "tests.dep_inputs"] if dep else [])
    if dep:
        env["DEP_INPUTS_DIR"] = str(tmp_path / "dep-inputs")
    command = [sys.executable, "-m", "pytest", "-v", "-n", "1", "--dist", "loadgroup", *addopts, *LEG, "test_hang.py"]
    start = time.monotonic()
    process = subprocess.Popen(
        command, cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
    )
    try:
        output, _ = process.communicate(timeout=280)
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
        "timeout_titles": text.count("+ Timeout +"),
        "crashed": "crashed" in text,
        "tail": text[-1500:],
    }


@pytest.mark.parametrize("body", ["pool", "event"])
@pytest.mark.parametrize("config", ["bare", "cov", "dep", "full"])
def test_plant_per_test_timeout_ends_a_hang(tmp_path: Path, body: str, config: str) -> None:
    result = run(tmp_path, POOL if body == "pool" else EVENT, config in ("cov", "full"), config in ("dep", "full"), {})
    pytest.fail(json.dumps({"body": body, "config": config, **result}, indent=1))


@pytest.mark.parametrize("config", ["bare", "full"])
def test_plant_measure_under_thread_noise(tmp_path: Path, config: str) -> None:
    out = tmp_path / "measure.txt"
    extra = {"PLANT_ROOT": str(ROOT), "PLANT_OUT": str(out), "PLANT_ROUNDS": "25"}
    result = run(tmp_path, MEASURE, config == "full", config == "full", extra)
    result["measure"] = out.read_text()[-6000:] if out.is_file() else "missing"
    pytest.fail(json.dumps({"config": config, **result}, indent=1))
