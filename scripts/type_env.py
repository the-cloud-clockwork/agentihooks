"""Run the strict type gate in a virtual environment built from the CI test lock.

basedpyright resolves third party types from the interpreter it is given, so a workstation venv that holds other
package versions counts other errors than the CI type gate job. This builds the same environment the CI job installs,
once per lock, and runs a type gate copy with it.
"""

import argparse
import fcntl
import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from scripts import ci_cpu_quota
from scripts.type_gate import DIRECT_IMPORTERS, worker_count

PYTHON = "3.12"
LOCK = ".github/test-requirements.lock"
CONSTRAINTS = ".github/test-constraints.txt"
EXCLUDES = ".github/test-excludes.txt"
INPUTS = ("pyproject.toml", LOCK, CONSTRAINTS, EXCLUDES)
EXTRAS = ("dev", "all")
HOME = Path.home() / ".cache" / "agentihooks" / "type-env"
READY = "ready"
STALE_SECONDS = 7 * 24 * 3600
MAX_ENVIRONMENTS = 3
TYPE_WORKERS = "AGENTIHOOKS_TYPE_WORKERS"
FLOOR = 2


def key(root: Path) -> str:
    """Return a digest of the Python version and every file that decides the CI test environment's packages."""
    digest = hashlib.sha256(PYTHON.encode())
    for name in INPUTS:
        path = root / name
        digest.update(f"\0{name}\0".encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def environment(
    root: Path, home: Path = HOME, execute: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run
) -> Path:
    """Return the interpreter of the environment for root's lock, building it when missing.

    A ready environment is reused under a shared lock per key, so a type gate run holding that lock for its grade never
    delays it. A build holds the lock exclusively and checks again under it, so concurrent runs on one lock build it
    once. Each use marks its environment, and a build removes environments unused for STALE_SECONDS or beyond the
    MAX_ENVIRONMENTS most recently used.
    """
    target = home / key(root)
    python = target / "bin" / "python"
    ready = target / READY
    home.mkdir(parents=True, exist_ok=True)
    with (home / f"{target.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        if ready.is_file() and python.is_file():
            ready.touch()
            return python
    with (home / f"{target.name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if ready.is_file() and python.is_file():
            ready.touch()
            return python
        execute(["uv", "venv", "-q", "--clear", "--python", PYTHON, str(target)], check=True)
        execute(
            [
                "uv",
                "pip",
                "install",
                "-q",
                "--python",
                str(python),
                "--constraint",
                str(root / LOCK),
                "--excludes",
                str(root / EXCLUDES),
                "-e",
                f"{root}[{','.join(EXTRAS)}]",
            ],
            env={**os.environ, "UV_CONSTRAINT": str(root / CONSTRAINTS)},
            check=True,
        )
        ready.touch()
    _prune(home, target)
    return python


def _prune(home: Path, keep: Path) -> None:
    """Remove environments other than keep that are unused for STALE_SECONDS or beyond the most recent ones.

    An environment whose lock another run holds, building it or grading with it, is skipped.
    """
    used: list[tuple[float, Path]] = []
    for stale in home.iterdir():
        if stale == keep or stale.is_symlink() or not stale.is_dir():
            continue
        try:
            marker = stale / READY
            used.append((marker.stat().st_mtime if marker.is_file() else stale.stat().st_mtime, stale))
        except FileNotFoundError:
            continue
    cutoff = time.time() - STALE_SECONDS
    for rank, (mtime, stale) in enumerate(sorted(used, reverse=True)):
        if mtime >= cutoff and rank < MAX_ENVIRONMENTS - 1:
            continue
        lock_path = home / f"{stale.name}.lock"
        with lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            shutil.rmtree(stale)
            lock_path.unlink()


def workers() -> int:
    """Return the type gate's own checker count raised to two, never above the CPUs this process may use.

    Those CPUs are the allowed CPUs, or every host CPU where affinity is unavailable, bounded by the cgroup CPU quota.
    """
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    return min(max(FLOOR, worker_count()), ci_cpu_quota.worker_count(cpus, ci_cpu_quota.quota_cpus()))


def main(argv: list[str] | None = None) -> int:
    """Run a type gate copy with the CI matched interpreter, forwarding every argument it does not own.

    The run holds a shared lock on its environment, so a concurrent prune leaves it in place. The gate gets the count
    `workers` returns as AGENTIHOOKS_TYPE_WORKERS unless the caller's environment sets one.
    """
    parser = argparse.ArgumentParser()
    parser.add_argument("--grader", type=Path, default=Path("scripts/type_gate.py"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--direct-importers", action="store_true")
    args, forwarded = parser.parse_known_args(argv)
    env = dict(os.environ)
    if TYPE_WORKERS not in env:
        env[TYPE_WORKERS] = str(workers())
    if args.direct_importers:
        env[DIRECT_IMPORTERS] = "1"
    try:
        python = environment(args.root)
        target = python.parents[1]
        with (target.parent / f"{target.name}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            command = [str(python), "-I", str(args.grader.resolve()), *forwarded]
            return subprocess.run(command, cwd=args.root, env=env).returncode
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"::error::The CI type environment could not run the type gate: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
