"""Fire-and-forget helper shared across hook handlers.

Rule: every hook that makes a network call, spawns a subprocess, or does
any I/O expected to take >0.5s MUST go through ``fork_and_call``. Hooks
return in <10ms; work proceeds detached in a grandchild that reparents
to init (pid 1 = systemd on laptop, tini on pod) and gets reaped there.

Failures are never propagated back to the hook. They go to:

- Child stdout/stderr → ``~/.agentihooks/logs/async-hooks.log``
- agentihooks log file via ``log()`` where available in the grandchild
- Exit code 124 on timeout (matches ``/usr/bin/timeout`` convention)

This is the canonical non-blocking primitive for the hook layer. Do not
``subprocess.Popen`` from hooks; fork here instead.
"""

from __future__ import annotations

import os
import pickle
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, NoReturn

from hooks.config import AGENTIHOOKS_HOME
from hooks.logfile import append_text, rotate_if_full
from scripts import owned_launches

_LOG_FILE = AGENTIHOOKS_HOME / "logs" / "async-hooks.log"
_WORKER = "import sys; from hooks._async import run_job; sys.argv[0] = 'hook-job'; run_job(*sys.argv[1:])"


def fork_and_call(
    func: Callable[..., Any],
    *args: Any,
    timeout_sec: int = 60,
    task_name: str = "hook-task",
    **kwargs: Any,
) -> None:
    """Run ``func(*args, **kwargs)`` in a fully detached grandchild running a fresh interpreter.

    Classic double-fork:
      1. fork → parent waitpids first child (<1ms) → returns to caller
      2. first child ``setsid()`` → new session
      3. first child forks again → exits (grandchild orphan → init)
      4. grandchild execs a fresh Python that loads the pickled job,
         arms signal.alarm(timeout_sec) and calls func(...)

    ``func`` must be importable by module and name; its arguments must pickle.
    The fresh interpreter matters: a forked child inherits import locks held by
    parent threads it does not have, and blocks forever on its first import.

    The grandchild redirects stdout + stderr to ``~/.agentihooks/logs/async-hooks.log``
    and closes inherited fds above stderr (Redis / OTel / transcript pipes)
    so parent resources never leak into the detached worker.

    Never raises. Fork failure / import failure / timeout all log + exit.
    """
    _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        job = _write_job(func, args, kwargs)
    except Exception as e:  # noqa: BLE001
        _best_effort_log(f"{task_name}: job not serializable: {type(e).__name__}: {e}")
        return
    try:
        home = owned_launches.state_home().resolve()
        scope = str(Path.cwd())
        record_id = owned_launches.prepare_job("hook-helper", timeout_sec, home=home, scope=scope)
        intermediate_id = (
            owned_launches.prepare_job("bounded-child", timeout_sec, home=home, scope=scope)
            if sys.platform != "win32"
            else ""
        )
    except (OSError, ValueError) as e:
        os.unlink(job)
        _best_effort_log(f"{task_name}: ownership preparation failed: {e}")
        return
    argv = [sys.executable, "-c", _WORKER, job, str(timeout_sec), task_name]
    env = _worker_env() | {"AGENTIHOOKS_OWNED_LAUNCH": record_id, "AGENTIHOOKS_OWNED_HOME": str(home)}
    if sys.platform == "win32":
        import subprocess

        rotate_if_full(_LOG_FILE)
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            with open(_LOG_FILE, "ab") as log, open(os.devnull, "rb") as devnull:
                proc = subprocess.Popen(argv, env=env, stdin=devnull, stdout=log, stderr=log, creationflags=flags)
            _claim_launch(record_id, proc.pid, home)
        except OSError as e:
            os.unlink(job)
            _best_effort_log(f"{task_name}: spawn failed: {e}")
        return
    try:
        pid = os.fork()
    except OSError as e:
        os.unlink(job)
        _best_effort_log(f"{task_name}: fork failed: {e}")
        return
    if pid > 0:
        _claim_launch(intermediate_id, pid, home)
        try:
            reaped, status = os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        else:
            _record_reaped(intermediate_id, reaped, status, home)
        return

    try:
        os.setsid()
    except OSError:
        pass
    try:
        pid2 = os.fork()
    except OSError:
        os._exit(0)
    if pid2 > 0:
        os._exit(0)

    try:
        _detach_stdio()
        _close_inherited_fds()
        os.execve(argv[0], argv, env)
    finally:
        os._exit(1)


def _claim_launch(record_id: str, pid: int, home: Path) -> None:
    try:
        owned_launches.claim_process(record_id, pid, home=home)
    except (OSError, ValueError, TypeError) as exc:
        _best_effort_log(f"ownership claim failed: {type(exc).__name__}: {exc}")


def _record_reaped(record_id: str, pid: int, status: int, home: Path) -> None:
    try:
        owned_launches.record_reaped(record_id, pid, status, home=home)
    except (OSError, ValueError, TypeError) as exc:
        _best_effort_log(f"reaped child record failed: {type(exc).__name__}: {exc}")


def _record_result(ticket: tuple[str, Path] | None, outcome: str) -> None:
    if ticket is None:
        return
    try:
        owned_launches.record_outcome(ticket[0], os.getpid(), outcome, home=ticket[1])
    except (OSError, ValueError, TypeError) as exc:
        _best_effort_log(f"worker result record failed: {type(exc).__name__}: {exc}")


def _detach_stdio() -> None:
    try:
        rotate_if_full(_LOG_FILE)
        log_fd = os.open(str(_LOG_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        os.dup2(log_fd, 1)
        os.dup2(log_fd, 2)
        os.close(log_fd)
        with open(os.devnull, "rb") as devnull:
            os.dup2(devnull.fileno(), 0)
    except OSError:
        pass


def _close_inherited_fds(start: int = 3, end: int = 1024) -> None:
    try:
        os.closerange(start, end)
    except OSError:
        pass


def _install_alarm(timeout_sec: int, task_name: str) -> None:
    def _expire() -> None:
        sys.stderr.write(_stamped(f"[async] {task_name}: TIMEOUT after {timeout_sec}s"))
        os._exit(124)

    if sys.platform == "win32":
        import threading

        timer = threading.Timer(max(1, timeout_sec), _expire)
        timer.daemon = True
        timer.start()
        return

    def _handler(signum, frame):  # noqa: ARG001
        _expire()

    signal.signal(signal.SIGALRM, _handler)
    signal.alarm(max(1, timeout_sec))


def _stamped(line: str) -> str:
    return f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {line}\n"


def _write_job(func: Callable[..., Any], args: tuple, kwargs: dict) -> str:
    fd, path = tempfile.mkstemp(prefix="async-job-", dir=_LOG_FILE.parent)
    with os.fdopen(fd, "wb") as handle:
        pickle.dump((func, args, kwargs), handle)
    return path


def _worker_env() -> dict[str, str]:
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (root, env.get("PYTHONPATH", "")) if p)
    return env


def leave(code: int) -> NoReturn:
    """End the process at once with code, past Python's exit handlers, after the bus request counts are written. No
    failure to write them changes the code, because a hook blocks an action by it."""
    try:
        counts = sys.modules.get("scripts.events.request_counts")
        if counts is not None:
            counts.flush()
    finally:
        os._exit(code)


def run_job(job: str, timeout_sec: str, task_name: str) -> None:
    ticket: tuple[str, Path] | None = None
    try:
        _install_alarm(int(timeout_sec), task_name)
        ticket = owned_launches.claim_environment()
        with open(job, "rb") as handle:
            func, args, kwargs = pickle.load(handle)
        os.unlink(job)
        func(*args, **kwargs)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(_stamped(f"[async] {task_name}: FAILED: {type(e).__name__}: {e}"))
        _record_result(ticket, f"failed: {type(e).__name__}")
        leave(1)
    _record_result(ticket, "completed")
    leave(0)


def _best_effort_log(msg: str) -> None:
    """Parent-side logging helper used when we can't even fork."""
    try:
        append_text(_LOG_FILE, f"[async] {msg}\n")
    except OSError:
        pass
