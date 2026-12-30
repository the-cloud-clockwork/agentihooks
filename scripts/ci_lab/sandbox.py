"""Per unit sandbox: private environment, port range, no network unless asked, process group killed at every exit.

The private HOME, TMPDIR and XDG folders are environment variables; the host filesystem stays shared, except the
read only trees, such as the grader and base trees, which bubblewrap binds read only.
"""

import contextlib
import hashlib
import json
import resource
import shutil
import signal
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from scripts.ci_lab import requirements
from scripts.ci_lab.worktrees import empty
from scripts.ci_mutation.runner import measure_process

__all__ = [
    "CannotRun",
    "Outcome",
    "PortAllocator",
    "PortRange",
    "Sandbox",
    "argv_for",
    "environment",
    "take_peak",
    "tree_bytes",
    "tree_peak",
    "whitelist_key",
]


class _Peak(threading.local):
    bytes: int = 0
    tree: int = 0


_PEAK = _Peak()


def tree_peak() -> int:
    """Return the most resident bytes all processes of a sandboxed run on this thread held at one time since the last
    take_peak, never below its largest single process."""
    return max(_PEAK.tree, _PEAK.bytes)


def take_peak() -> int:
    """Return the largest peak resident bytes a sandboxed run on this thread reached since the last take, and start
    counting again from zero, the figure of the whole tree included."""
    peak = _PEAK.bytes
    _PEAK.bytes = _PEAK.tree = 0
    return peak


def _sizes(table: Path) -> dict[str, int]:
    """Return the sizes in bytes a process table names, none for a process that ended or that this one may not read."""
    with contextlib.suppress(OSError):
        rows = (line.split() for line in table.read_text().splitlines())
        return {row[0].rstrip(":"): int(row[1]) * 1024 for row in rows if row[2:] == ["kB"] and row[1].isdecimal()}
    return {}


class _Memory(NamedTuple):
    """The resident, high water and private bytes of a process: equal in a child that still borrows the memory of its
    parent before its exec, while a forked copy shares its pages and so keeps few of them private."""

    resident: int
    highest: int
    private: int


def _held(process: Path) -> tuple[int, _Memory]:
    """Return the share a live process has of its resident pages plus what it once held above them, its high water mark
    when the kernel names no share, and 0 for one that ended, with the figures that name its memory."""
    status = _sizes(process / "status")
    rollup = _sizes(process / "smaps_rollup")
    resident, highest = status.get("VmRSS", 0), status.get("VmHWM", 0)
    private = rollup.get("Private_Clean", 0) + rollup.get("Private_Dirty", 0)
    held = rollup["Pss"] + max(0, highest - resident) if "Pss" in rollup else highest
    return held, _Memory(resident, highest, private)


def tree_bytes(root: int, proc: Path = Path("/proc")) -> int:
    """Return the bytes held together by the live processes that descend from root or whose session it leads, root
    included. A page several processes share counts once, the memory a child borrows from its parent until its exec
    included, and what a process held between two readings still counts. A parent may change that memory meanwhile, so
    a child borrows it when the parent's figures lie between two readings of the child."""
    rows: dict[int, tuple[int, int]] = {}
    for folder in proc.iterdir():
        if folder.name.isdigit():
            with contextlib.suppress(OSError):
                fields = (folder / "stat").read_text().rpartition(")")[2].split()
                rows[int(folder.name)] = int(fields[1]), int(fields[3])
    members = {pid for pid, (_, session) in rows.items() if root in (pid, session)}
    while found := {pid for pid, (parent, _) in rows.items() if parent in members} - members:
        members |= found
    read = {pid: _held(proc / str(pid)) for pid in members}
    borrowed: set[int] = set()
    for pid in members:
        parent = rows[pid][0]
        if parent not in read or not read[pid][1].private:
            continue
        if read[pid][1] == read[parent][1]:
            borrowed.add(pid)
            continue
        before, lent, after = (_held(proc / str(member)) for member in (pid, parent, pid))
        read[parent] = max(read[parent][0], lent[0]), lent[1]
        read[pid] = max(read[pid][0], before[0], after[0]), after[1]
        figures = zip(lent[1], before[1], after[1], strict=True)
        if after[1].private and all(min(pair) <= size <= max(pair) for size, *pair in figures):
            borrowed.add(pid)
    return sum(held for pid, (held, _) in read.items() if pid not in borrowed)


class Overgrown(RuntimeError):
    """The processes of a run hold more memory together than requirements.RUN_LIMIT."""


def _watch(root: int) -> None:
    """Keep the most bytes the run's processes held together; raise Overgrown, which ends the run, past the limit."""
    held = tree_bytes(root)
    _PEAK.tree = max(_PEAK.tree, held)
    if held > requirements.RUN_LIMIT:
        raise Overgrown(
            f"the lab ended this run: its processes held {held // 2**20} MiB together, "
            f"over the {requirements.RUN_LIMIT // 2**20} MiB one run may hold"
        )


def _measured(command: list[str], cwd: Path, timeout: float, log: Path) -> tuple[int | None, int]:
    """Run command and return its code and peak; a run ended for its memory answers as killed and its log says why."""
    try:
        return measure_process(command, cwd, timeout, log, _watch)
    except Overgrown as error:
        with log.open("a") as stream:
            stream.write(f"\n{error}\n")
        return -signal.SIGKILL, 0


class CannotRun(RuntimeError):
    """The unit cannot run on this worker, so its verdict is red. missing names the packages the lab's cache lacks when
    that is why, which holds for every unit of the head on every worker."""

    missing: tuple[str, ...] = ()


@dataclass(frozen=True)
class PortRange:
    first: int
    last: int


@dataclass(frozen=True)
class Outcome:
    """How a run ended, its log and the environment it got, which its repr leaves out."""

    code: int | None
    log: Path
    env: Mapping[str, str] = field(repr=False)


class PortAllocator:
    """Hands out disjoint port ranges of one width from a fixed span of ports."""

    def __init__(self, first: int, last: int, width: int) -> None:
        starts = range(first, last - width + 2, width)
        self._free = [PortRange(first=start, last=start + width - 1) for start in starts]
        self._lock = threading.Lock()

    def take(self) -> PortRange:
        """Take the next free range, or raise CannotRun when every range is taken."""
        with self._lock:
            if not self._free:
                raise CannotRun("no free port range")
            return self._free.pop(0)

    def give(self, ports: PortRange) -> None:
        """Return a range taken from this allocator."""
        with self._lock:
            self._free.append(ports)


def whitelist_key(whitelist: Mapping[str, str]) -> str:
    """The sha256 of the canonical JSON of the whitelisted names and values, the sandbox's part of a batch key."""
    text = json.dumps(dict(whitelist), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def environment(directory: Path, ports: PortRange, whitelist: Mapping[str, str], temporary: Path) -> dict[str, str]:
    """The whole environment of a unit run in directory with its temporary folder: the whitelist under the private
    variables."""
    home = directory / "home"
    return {
        **whitelist,
        "HOME": str(home),
        "TMPDIR": str(temporary),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_RUNTIME_DIR": str(directory / "runtime"),
        "TZ": "UTC",
        "LANG": "C.UTF-8",
        "CI": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
        "CI_LAB_PORT_FIRST": str(ports.first),
        "CI_LAB_PORT_LAST": str(ports.last),
    }


def argv_for(
    argv: Sequence[str], env: Mapping[str, str], bwrap: str | None, readonly: Sequence[Path] = (), net: bool = False
) -> list[str]:
    """The command that runs argv with exactly env, inside bubblewrap unless bwrap is None.

    Inside bubblewrap each readonly tree is bound read only over the root bind, and the unit has no network unless net.
    """
    binds = [arg for tree in readonly for arg in ("--ro-bind", str(tree), str(tree))]
    network = [] if net else ["--unshare-net"]
    isolation = [] if bwrap is None else [bwrap, "--dev-bind", "/", "/", *binds, *network, "--die-with-parent", "--"]
    return ["env", "-i", *(f"{name}={value}" for name, value in sorted(env.items())), *isolation, *argv]


def _bwrap(net: bool, readonly: Sequence[Path]) -> str | None:
    """The bubblewrap executable the unit needs, None for a unit with network and no read only trees.

    Raises CannotRun when the unit needs bubblewrap and it is not installed.
    """
    if net and not readonly:
        return None
    path = shutil.which("bwrap")
    if path is None:
        unit = "a unit with read only trees" if readonly else "a unit without network"
        raise CannotRun(f"bwrap is not installed, so {unit} cannot run")
    return path


class Sandbox:
    """Runs units from cwd, each in a private directory under root with a port range and the whitelisted environment.

    Each readonly tree must be an absolute path; it is bound read only inside bubblewrap, where a unit given one runs.
    """

    def __init__(
        self, root: Path, cwd: Path, ports: PortAllocator, whitelist: Mapping[str, str], readonly: Sequence[Path] = ()
    ) -> None:
        self.root = root
        self.cwd = cwd
        self.ports = ports
        self.whitelist = dict(whitelist)
        self.readonly = tuple(readonly)

    def run(self, argv: Sequence[str], timeout: float, net: bool = False) -> Outcome:
        """Run argv in its own session and kill its process group when it exits; the code is None when timeout ended it
        and that of a killed process when its memory did.

        The run directory, the log's parent, keeps the private folders for the caller to remove. TMPDIR sits outside
        it, in the worker's own temporary folder, so a unix socket under pytest's temp folders fits the 107 byte limit
        of its path; it is removed when the run ends, and one that resists removal is left behind.
        """
        bwrap = _bwrap(net, self.readonly)
        ports = self.ports.take()
        try:
            directory = Path(tempfile.mkdtemp(dir=self.root))
            temporary = Path(tempfile.mkdtemp())
            try:
                env = environment(directory, ports, self.whitelist, temporary)
                for name in ("HOME", "XDG_RUNTIME_DIR"):
                    Path(env[name]).mkdir(mode=0o700)
                log = directory / "log.txt"
                command = argv_for(argv, env, bwrap, self.readonly, net)
                code, peak = _measured(command, self.cwd, timeout, log)
            finally:
                with contextlib.suppress(OSError):
                    empty(temporary)
                    temporary.rmdir()
            if _PEAK.tree and peak <= resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024:
                peak = min(peak, _PEAK.tree)
            _PEAK.bytes = max(_PEAK.bytes, peak)
            return Outcome(code=code, log=log, env=env)
        finally:
            self.ports.give(ports)
