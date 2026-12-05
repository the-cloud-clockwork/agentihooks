import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal


def observe(root: Path, seconds: float) -> Literal["running", "failed", "passed"]:
    from scripts.ci_prepush import passed, stamp_path

    stamp = stamp_path(root)
    state = stamp.with_name("ci_prepush.run")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    with stamp.with_name("ci_prepush.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "running"
        record = state.read_text().split() if state.is_file() else []
        if len(record) == 3 and record[0] == head:
            return "passed" if passed(root) else "failed"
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
            worker.wait(seconds)
        except subprocess.TimeoutExpired:
            return "running"
    return "passed" if passed(root) else "failed"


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
