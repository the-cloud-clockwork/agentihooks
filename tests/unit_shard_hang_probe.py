import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def test_queue_instrumented_timeout_reproduction(tmp_path: Path) -> None:
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "unit-shard-hang"
    report.mkdir(parents=True, exist_ok=True)
    plugin = tmp_path / "hang_probe_plugin.py"
    plugin.write_text(
        "import faulthandler, os, signal, pytest\n"
        "from pathlib import Path\n"
        "handles = []\n"
        "def pytest_configure(config):\n"
        "    p = Path(os.environ['HANG_PROBE_REPORT'])\n"
        "    h = (p / f'stack-{os.getpid()}.txt').open('w')\n"
        "    handles.append(h)\n"
        "    faulthandler.register(signal.SIGUSR2, file=h, all_threads=True)\n"
        "    (p / f'pid-{os.getpid()}').write_text(str(os.getpid()))\n"
        "@pytest.fixture(autouse=True, params=range(12))\n"
        "def hang_repeat(request):\n"
        "    return request.param\n"
    )
    env = {
        **os.environ,
        "HANG_PROBE_REPORT": str(report),
        "PYTHONPATH": str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", ""),
        "DEP_INPUTS_DIR": str(report / "dep-inputs"),
        "PYTHONUNBUFFERED": "1",
    }
    args = [
        sys.executable,
        "-m",
        "pytest",
        "tests/test_ci_semgrep_workers.py",
        "tests/test_swarm_v2_telemetry.py",
        "-v",
        "-n",
        "2",
        "--dist",
        "loadgroup",
        "-p",
        "hang_probe_plugin",
        "-p",
        "tests.dep_inputs",
        "--cov=hooks",
        "--cov=scripts",
        "--cov-context=test",
        "--cov-report=",
        "--timeout=60",
        "--timeout-method=thread",
        "-o",
        "faulthandler_timeout=45",
        "--tb=short",
    ]
    print("PROBE invocation", json.dumps(args), flush=True)
    started = time.monotonic()
    with (report / "pytest.log").open("w") as output:
        process = subprocess.Popen(args, env=env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            for tick in range(24):
                try:
                    process.wait(timeout=15)
                    break
                except subprocess.TimeoutExpired:
                    snapshot = {}
                    for entry in report.glob("pid-*"):
                        pid = int(entry.read_text())
                        tasks = Path(f"/proc/{pid}/task")
                        if not tasks.exists():
                            continue
                        rows = {}
                        for task in tasks.iterdir():
                            row = {}
                            for name in ("wchan", "syscall", "stack"):
                                try:
                                    row[name] = (task / name).read_text()
                                except OSError as exc:
                                    row[name] = str(exc)
                            rows[task.name] = row
                        snapshot[str(pid)] = rows
                    (report / f"native-{tick}.json").write_text(json.dumps(snapshot, indent=2))
                    for pid in snapshot:
                        os.kill(int(pid), signal.SIGUSR2)
                    print(
                        "PROBE elapsed", round(time.monotonic() - started), "states", json.dumps(snapshot), flush=True
                    )
            if process.poll() is None:
                print("PROBE external deadline expired", flush=True)
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
    lines = (report / "pytest.log").read_text().splitlines()
    print("PROBE result", process.returncode, "elapsed", round(time.monotonic() - started), flush=True)
    print("\n".join(lines[-80:]), flush=True)
    assert process.returncode == 0
