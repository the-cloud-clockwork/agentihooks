import contextlib
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Literal


def observe(root: Path, seconds: float) -> Literal["running", "failed", "passed"]:
    from scripts.ci_prepush import passed, stamp_path

    deadline = time.monotonic() + seconds
    stamp = stamp_path(root)
    state = stamp.with_name("ci_prepush.run")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    with stamp.with_name("ci_prepush.lock").open("a") as lock:
        if not take(lock, state, head, deadline):
            return "running"
        record = state.read_text().split() if state.is_file() else []
        if len(record) == 3 and record[0] == head:
            return "passed" if passed(root) else "failed"
        owner = state.with_suffix(".pid")
        owner.unlink(missing_ok=True)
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
        owner.write_text(f"{head} {worker.pid}")
        try:
            worker.wait(deadline - time.monotonic())
        except subprocess.TimeoutExpired:
            return "running"
    return "passed" if passed(root) else "failed"


def take(lock: IO[str], state: Path, head: str, deadline: float) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        group = stale(state, head)
    if group is None:
        return False
    with contextlib.suppress(ProcessLookupError):
        os.killpg(group, signal.SIGTERM)
    while time.monotonic() < deadline:
        time.sleep(0.01)
        with contextlib.suppress(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
    return False


def stale(state: Path, head: str) -> int | None:
    record = state.read_text().split() if state.is_file() else []
    owner = state.with_suffix(".pid")
    worker = owner.read_text().split() if owner.is_file() else []
    if record[:1] in ([], [head]) or worker[:1] != record[:1]:
        return None
    return int(worker[1])


def work(root: Path, head: str, state: Path, descriptor: int) -> int:
    started = time.monotonic()
    env = {**os.environ, "AGENTIHOOKS_PREPUSH_HEAD": head}
    code = subprocess.run(
        [sys.executable, "-m", "scripts.ci_prepush"], cwd=root, env=env, pass_fds=(descriptor,)
    ).returncode
    stamp = state.with_suffix("")
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, text=True)
    if stamp.is_file() and (dirty or stamp.read_text() != head):
        stamp.unlink()
    if not dirty:
        state.write_text(f"{head} {code} {time.monotonic() - started:.6f}")
    return code


if __name__ == "__main__":
    raise SystemExit(work(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), int(sys.argv[4])))
