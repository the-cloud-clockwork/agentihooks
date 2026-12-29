import os
import time
from dataclasses import dataclass
from pathlib import Path

READ_BYTES = 65536
ZOMBIE = "Z"


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    pgid: int
    sid: int
    start_time: int
    state: str
    comm: str
    argv: tuple[str, ...]


def read(path: Path | str) -> bytes:
    handle = os.open(path, os.O_RDONLY)
    try:
        return b"".join(iter(lambda: os.read(handle, READ_BYTES), b""))
    finally:
        os.close(handle)


def _process(pid: int, proc: Path) -> Process | None:
    try:
        stat = read(f"{proc}/{pid}/stat").decode("utf-8")
        tail = stat.rsplit(")", 1)[1].split()
        argv = tuple(item.decode(errors="replace") for item in read(f"{proc}/{pid}/cmdline").split(b"\0") if item)
        comm = read(f"{proc}/{pid}/comm").decode("utf-8").strip()
        return Process(
            pid=pid,
            ppid=int(tail[1]),
            pgid=int(tail[2]),
            sid=int(tail[3]),
            start_time=int(tail[19]),
            state=tail[0],
            comm=comm,
            argv=argv,
        )
    except (OSError, IndexError, ValueError):
        return None


def find(pid: int, proc: Path = Path("/proc")) -> Process | None:
    """The process with this number, None when it is gone or this system has no process folder."""
    return _process(pid, proc)


def start_time(pid: int, proc: Path = Path("/proc")) -> int | None:
    try:
        return int((proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def age(process: Process) -> float:
    """Seconds since the process started."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - process.start_time / os.sysconf("SC_CLK_TCK")


def folder(pid: int, proc: Path = Path("/proc")) -> str:
    """The folder of the process, for an agent the one it was started in; empty when it cannot be read."""
    try:
        return os.readlink(proc / str(pid) / "cwd")
    except OSError:
        return ""


def processes(proc: Path = Path("/proc")) -> dict[int, Process]:
    try:
        pids = [int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return {}
    return {item.pid: item for pid in pids if (item := _process(pid, proc)) is not None}


def _target(process: Process) -> str:
    names = {process.comm, *(Path(value).name for value in process.argv[:2])}
    if "claude" in names or any(value.endswith("claude-code/cli.js") for value in process.argv[:2]):
        return "claude"
    if any(value == "codex" or value.startswith("codex-") for value in names):
        return "codex"
    return ""
