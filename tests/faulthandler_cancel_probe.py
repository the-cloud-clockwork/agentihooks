import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def test_a_blocked_dump_prevents_timeout_reporting_until_its_pipe_is_drained(tmp_path: Path) -> None:
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "faulthandler-cancel"
    report.mkdir(parents=True, exist_ok=True)
    sample = tmp_path / "test_bound.py"
    sample.write_text(
        "import faulthandler, os, signal, subprocess, sys, threading\n"
        "from pathlib import Path\n"
        "capture = open(os.environ['PROBE_CAPTURE_PATH'], 'w')\n"
        "faulthandler.register(signal.SIGUSR2, file=capture, all_threads=True)\n"
        "def test_communicate_bound():\n"
        "    threading.Timer(.8, lambda: Path(os.environ['PROBE_TIMER_PATH']).write_text('fired')).start()\n"
        "    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], stdout=subprocess.PIPE)\n"
        "    faulthandler.dump_traceback_later(.1, file=int(os.environ['PROBE_DUMP_FD']))\n"
        "    print('BOUND communicate starts', flush=True)\n"
        "    try:\n"
        "        p.communicate(timeout=.4)\n"
        "    except subprocess.TimeoutExpired:\n"
        "        print('BOUND communicate expired', flush=True)\n"
        "        raise\n"
        "    finally:\n"
        "        p.kill()\n"
        "        p.wait(timeout=.2)\n"
        "        print('BOUND child reaped', flush=True)\n"
    )
    outcomes = {}
    for mode in ("pipe", "file"):
        read_fd, write_fd = os.pipe()
        capacity = fcntl.fcntl(write_fd, fcntl.F_GETPIPE_SZ)
        os.write(write_fd, b"x" * capacity)
        with (report / f"{mode}-stack.txt").open("w") as stack, (report / f"{mode}-pytest.log").open("w") as output:
            dump_fd = write_fd if mode == "pipe" else stack.fileno()
            args = [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                str(sample),
                "-s",
                "-v",
                "--timeout=1",
                "--timeout-method=thread",
                "--tb=short",
                "-p",
                "no:cacheprovider",
            ]
            env = {
                **os.environ,
                "PROBE_DUMP_FD": str(dump_fd),
                "PYTHONUNBUFFERED": "1",
                "PROBE_CAPTURE_PATH": str(report / f"{mode}-cancel-stack.txt"),
                "PROBE_TIMER_PATH": str(report / f"{mode}-timer.txt"),
            }
            started = time.monotonic()
            process = subprocess.Popen(
                args, env=env, stdout=output, stderr=subprocess.STDOUT, pass_fds=(dump_fd,), start_new_session=True
            )
            blocked = False
            before_release = None
            try:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    blocked = True
                    states = {}
                    for task in Path(f"/proc/{process.pid}/task").iterdir():
                        states[task.name] = {name: (task / name).read_text() for name in ("wchan", "syscall")}
                    (report / f"{mode}-native.json").write_text(json.dumps(states, indent=2))
                    print("BOUND blocked", mode, json.dumps(states), flush=True)
                    before_release = {
                        "timer_fired": (report / f"{mode}-timer.txt").exists(),
                        "log": (report / f"{mode}-pytest.log").read_text(),
                    }
                    os.kill(process.pid, signal.SIGUSR2)
                    time.sleep(0.05)
                    os.set_blocking(read_fd, False)
                    drained = bytearray()
                    while process.poll() is None and time.monotonic() - started < 6:
                        try:
                            drained.extend(os.read(read_fd, capacity))
                        except BlockingIOError:
                            time.sleep(0.01)
                    (report / "pipe-dump.txt").write_bytes(drained)
                    process.wait(timeout=1)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)
                os.close(write_fd)
                os.close(read_fd)
            log = (report / f"{mode}-pytest.log").read_text()
            outcomes[mode] = {
                "blocked": blocked,
                "before_release": before_release,
                "timer_fired": (report / f"{mode}-timer.txt").exists(),
                "seconds": time.monotonic() - started,
                "code": process.returncode,
                "log": log,
            }
            print("BOUND outcome", mode, json.dumps(outcomes[mode]), flush=True)
    (report / "outcomes.json").write_text(json.dumps(outcomes, indent=2))
    assert outcomes["pipe"]["blocked"]
    assert not outcomes["file"]["blocked"]
    assert not outcomes["pipe"]["before_release"]["timer_fired"]
    assert "pytest_exception_interact" in (report / "pipe-cancel-stack.txt").read_text()
    for outcome in outcomes.values():
        assert "BOUND communicate expired" in outcome["log"]
        assert "BOUND child reaped" in outcome["log"]
        assert outcome["code"] != 0
