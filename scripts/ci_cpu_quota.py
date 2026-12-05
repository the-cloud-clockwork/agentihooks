import math
import os
import sys
from pathlib import Path, PurePosixPath

CGROUP = Path("/sys/fs/cgroup")


def _v2_limit(path: Path) -> float | None:
    try:
        quota, period = (path / "cpu.max").read_text().split()
    except (OSError, ValueError):
        return None
    return None if quota == "max" else int(quota) / int(period)


def _v1_limit(path: Path) -> float | None:
    try:
        quota = int((path / "cpu.cfs_quota_us").read_text())
        period = int((path / "cpu.cfs_period_us").read_text())
    except (OSError, ValueError):
        return None
    return None if quota <= 0 else quota / period


def _chain(root: Path, relative: str) -> list[Path]:
    path = root / PurePosixPath(relative).relative_to("/")
    return [path, *path.parents[: len(path.relative_to(root).parts)]]


def quota_cpus(root: Path = CGROUP, proc_cgroup: Path = Path("/proc/self/cgroup")) -> float | None:
    try:
        lines = proc_cgroup.read_text().splitlines()
    except OSError:
        lines = []
    limits: list[float | None] = []
    for line in lines:
        _, controllers, relative = line.split(":", 2)
        if controllers == "":
            limits += [_v2_limit(p) for p in _chain(root, relative)]
        elif "cpu" in controllers.split(","):
            base = root / "cpu" if (root / "cpu").is_dir() else root / controllers
            limits += [_v1_limit(p) for p in _chain(base, relative)]
    finite = [limit for limit in limits if limit is not None]
    return min(finite) if finite else None


def worker_count(cpus: int, quota: float | None) -> int:
    return max(1, min(cpus, int(quota))) if quota is not None else max(1, cpus)


def requested_cpus() -> float:
    raw = os.environ.get("CI_CPU_REQUEST_MILLICORES", "1850")
    if not raw.isdecimal() or int(raw) <= 0:
        raise SystemExit("CI_CPU_REQUEST_MILLICORES must be a positive integer")
    cpus = int(raw) / 1000
    source = "pod metadata" if "CI_CPU_REQUEST_MILLICORES" in os.environ else "versioned queue request"
    print(f"queue CPU request {cpus:g}: {source}", file=sys.stderr)
    return cpus


def request_workers(cpus: float) -> int:
    return math.ceil(cpus)


def active_workers() -> int:
    cpus, quota = len(os.sched_getaffinity(0)), quota_cpus()
    workers = worker_count(cpus, quota)
    mode = os.environ.get("CI_CPU_REQUEST_LIMIT")
    if mode in {"floor", "request"}:
        if "CI_CPU_REQUEST_MILLICORES" in os.environ:
            requested = requested_cpus()
            limit = max(1, math.floor(requested)) if mode == "floor" else request_workers(requested)
            workers = min(workers, limit)
    elif mode:
        workers = min(workers, request_workers(requested_cpus()))
    print(f"pytest workers {workers}: cpu quota {quota}, affinity {cpus}", file=sys.stderr)
    return workers


def main() -> None:
    print(active_workers())


if __name__ == "__main__":
    main()
