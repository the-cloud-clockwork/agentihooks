import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Literal

DEADLINE_S = 600.0
POLL_S = 0.05


def observe(root: Path, seconds: float) -> Literal["running", "failed", "passed"]:
    from scripts.ci_prepush import passed, stamp_path

    until = time.monotonic() + seconds
    stamp = stamp_path(root)
    state = stamp.with_name("ci_prepush.run")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    with stamp.with_name("ci_prepush.lock").open("a") as lock:
        if not acquire(lock, until):
            return "running"
        record = state.read_text().split() if state.is_file() else []
        if len(record) == 3 and record[0] == head:
            if passed(root):
                return "passed"
            if record[1] != "0":
                return "failed"
        state.write_text(head)
        with stamp.with_name("ci_prepush.log").open("wb") as log:
            worker = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), str(root), head, str(state), str(lock.fileno())],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                pass_fds=(lock.fileno(),),
            )
        try:
            worker.wait(max(0.0, until - time.monotonic()))
        except subprocess.TimeoutExpired:
            return "running"
    return "passed" if passed(root) else "failed"


def acquire(lock: IO[str], until: float) -> bool:
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            left = until - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(POLL_S, left))


def work(root: Path, head: str, state: Path, descriptor: int) -> int:
    started = time.monotonic()
    state.write_text(f"{head} running:{os.getpid()}:{time.time():.0f}")
    env = {**os.environ, "AGENTIHOOKS_PREPUSH_HEAD": head, "GIT_OPTIONAL_LOCKS": "0"}
    code = grade(root, env, descriptor)
    stamp = state.with_suffix("")
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, env=env)
    if stamp.is_file() and (dirty or stamp.read_text() != head):
        stamp.unlink()
    if code is None:
        return 1
    if not dirty:
        state.write_text(f"{head} {code or int(not stamp.is_file())} {time.monotonic() - started:.6f}")
    return code


def grade(root: Path, env: dict[str, str], descriptor: int) -> int | None:
    gate = subprocess.Popen(
        [sys.executable, "-m", "scripts.ci_prepush"], cwd=root, env=env, pass_fds=(descriptor,), process_group=0
    )
    try:
        return gate.wait(DEADLINE_S)
    except subprocess.TimeoutExpired:
        os.killpg(gate.pid, signal.SIGKILL)
        gate.wait()
        print(f"ci_prepush: the gate ran past {DEADLINE_S:g} seconds and was stopped; the next Stop runs it again.")
        return None


if __name__ == "__main__":
    raise SystemExit(work(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), int(sys.argv[4])))
