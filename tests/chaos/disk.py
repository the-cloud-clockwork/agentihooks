"""Plays a power cut on the files of a program: every write the program never synced is taken away.

A power cut loses what the kernel still held in memory. `python -m tests.chaos.disk JOURNAL PROGRAM ARG...` runs
PROGRAM under ptrace and appends to JOURNAL its process id, then one line for every fsync and fdatasync with the size
the file had, and one for every file opened for synchronous writing. `cut(folder, journal)` plays the cut on the
files of the ended program: a file keeps the bytes of its last sync, a file written synchronously keeps all of them
and a file never synced is empty. Names stay, as on a filesystem that writes its directories at once.
`settle(folder, journal)` writes every file down as it stands, as the kernel does once a write is some seconds old.

A file is known by its device and inode. The watch keeps every file it noted open, so no later file gets the number
of a deleted one while the program runs; a line of `settle` names the path too and counts only while that path still
holds that inode; and `cut` leaves a journal of exactly the files that are left.

A seccomp filter stops the program only at those calls, so everything else runs at full speed. A signal sent to the
tracer reaches the program; a program that is killed takes the tracer with it, and the other way round. With
DISK_SYNC_S set, every sync holds its thread that many seconds, one sync at a time, as a drive that takes so long.
No sync and no synchronous write reaches the drive the program's files are on: the journal alone says what a cut
keeps, so a play takes as long on a slow drive as on a fast one.
"""

import ctypes
import os
import platform
import resource
import signal
import stat
import struct
import sys
import time
from pathlib import Path

TRACEME, CONT, SYSCALL, SETOPTIONS, GET_SYSCALL_INFO = 0, 7, 24, 0x4200, 0x420E
SYSGOOD, FORK, VFORK, CLONE, EXEC, SECCOMP, EXITKILL = 0x1, 0x2, 0x4, 0x8, 0x10, 0x80, 0x100000
OPTIONS = SYSGOOD | FORK | VFORK | CLONE | EXEC | SECCOMP | EXITKILL
SECCOMP_EVENT, SYSCALL_STOP, AT_EXIT = 7, signal.SIGTRAP | 0x80, 2
EVERY_CHILD = 0x40000000
NO_NEW_PRIVS, SET_SECCOMP, FILTER = 38, 22, 2
ALLOW, TRACE = 0x7FFF0000, 0x7FF00000
LOAD, EQUAL, ANY_BIT, RETURN = 0x20, 0x15, 0x45, 0x06
SYNCHRONOUS = 0o10000
WHOLE = -1
SYNC_TAKES = "DISK_SYNC_S"
PASSED_ON = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1, signal.SIGUSR2)
CALLS = {
    "x86_64": (0xC000003E, {"fsync": 74, "fdatasync": 75, "openat": 257, "open": 2}),
    "aarch64": (0xC00000B7, {"fsync": 82, "fdatasync": 83, "openat": 56}),
}
PEEK, POKE = 3, 6
SYNCHRONOUS_FLAGS = 0o4010000
SPARED = {"x86_64": (120, 24, {257: 96, 2: 104})}

libc = ctypes.CDLL(None, use_errno=True)
libc.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
libc.ptrace.restype = ctypes.c_long
libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]


class Program(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ushort), ("rows", ctypes.c_void_p)]


def program(arch: int, calls: dict[str, int]) -> bytes:
    """The filter: stop for the tracer at a sync and at an open that asks for synchronous writes, allow the rest."""
    rows: list[tuple[int, int | str, int | str, int]] = [(LOAD, 0, 0, 4), (EQUAL, 0, "allow", arch), (LOAD, 0, 0, 0)]
    rows += [(EQUAL, "trace", 0, calls[name]) for name in ("fsync", "fdatasync")]
    for name, flags in (("openat", 32), ("open", 24)):
        if name in calls:
            rows += [(EQUAL, 0, 2, calls[name]), (LOAD, 0, 0, flags), (ANY_BIT, "trace", "allow", SYNCHRONOUS)]
    rows += [(RETURN, 0, 0, ALLOW), (RETURN, 0, 0, TRACE)]
    ends = {"allow": len(rows) - 2, "trace": len(rows) - 1}

    def jump(at: int, to: int | str) -> int:
        return ends[to] - at - 1 if isinstance(to, str) else to

    return b"".join(
        struct.pack("<HBBI", code, jump(at, yes), jump(at, no), value) for at, (code, yes, no, value) in enumerate(rows)
    )


def become(argv: list[str]) -> None:
    """In the child: ask to be traced, install the filter, wait for the tracer's options and become the program."""
    code = program(*CALLS[platform.machine()])
    held = ctypes.create_string_buffer(code, len(code))
    filter_ = Program(len(code) // 8, ctypes.cast(held, ctypes.c_void_p))
    libc.ptrace(TRACEME, 0, None, None)
    libc.prctl(NO_NEW_PRIVS, 1, None, 0, 0)
    if libc.prctl(SET_SECCOMP, FILTER, ctypes.byref(filter_), 0, 0):
        raise OSError(ctypes.get_errno(), "the seccomp filter was refused")
    os.kill(os.getpid(), signal.SIGSTOP)
    os.execvp(argv[0], argv)


def call(tid: int) -> tuple[int, int, int]:
    """What the stopped thread is at: entry, exit or filter stop, then the call's number and first argument, or at an
    exit its result."""
    held = ctypes.create_string_buffer(88)
    libc.ptrace(GET_SYSCALL_INFO, tid, len(held), held)
    first, second = struct.unpack_from("<qq", held.raw, 24)
    return held.raw[0], first, second


class Watch:
    """Follows the threads of one program and writes its syncs to the journal."""

    def __init__(self, journal: int, syncs: set[int], takes_s: float = 0.0) -> None:
        self.journal, self.syncs, self.seen, self.kept = journal, syncs, set[int](), dict[str, int]()
        self.takes_s = takes_s
        self.spare = SPARED.get(platform.machine())

    def spared(self, tid: int, number: int) -> None:
        """Keep the stopped call from the drive the play runs on, whose speed is not the played drive's: a sync
        becomes a call that does nothing and an open loses its synchronous flags. `SPARED` names for a machine where
        a stopped thread keeps its call's number, the number of a call that does nothing and answers 0 as a sync
        does, and where each open keeps its flags; on a machine it does not name the call goes on as it is."""
        if self.spare is None:
            return
        at, nothing, flags = self.spare
        if number in self.syncs:
            libc.ptrace(POKE, tid, at, nothing)
        elif number in flags:
            libc.ptrace(POKE, tid, flags[number], libc.ptrace(PEEK, tid, flags[number], None) & ~SYNCHRONOUS_FLAGS)

    def note(self, tid: int, descriptor: int, whole: bool) -> None:
        opened = f"/proc/{tid}/fd/{descriptor}"
        try:
            held = os.stat(opened)
            if not stat.S_ISREG(held.st_mode):
                return
            name = f"{held.st_dev}:{held.st_ino}"
            if name not in self.kept:
                self.kept[name] = os.open(opened, os.O_PATH)
        except OSError:
            return
        os.write(self.journal, f"{name} {WHOLE if whole else held.st_size}\n".encode())
        if self.takes_s:
            time.sleep(self.takes_s)

    def stopped(self, tid: int, status: int) -> tuple[int, int]:
        """The request that lets the thread go on, and the signal it is handed."""
        sent, event, new = os.WSTOPSIG(status), status >> 16, tid not in self.seen
        self.seen.add(tid)
        if event == SECCOMP_EVENT:
            _, number, descriptor = call(tid)
            self.spared(tid, number)
            if number not in self.syncs:
                return SYSCALL, 0
            self.note(tid, descriptor, False)
            return CONT, 0
        if sent == SYSCALL_STOP:
            at, result, _ = call(tid)
            if at != AT_EXIT:
                return SYSCALL, 0
            if result >= 0:
                self.note(tid, result, True)
            return CONT, 0
        if event or sent == signal.SIGTRAP or (new and sent == signal.SIGSTOP):
            return CONT, 0
        return CONT, sent


def run(journal: Path, argv: list[str]) -> int:
    """Run the program to its end under the watch; the exit status is the program's, 128 and the signal if one ended it."""
    out = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (most, most))
    child = os.fork()
    if child == 0:
        become(argv)
    for sent in PASSED_ON:
        signal.signal(sent, lambda number, _frame: os.kill(child, number))
    os.waitpid(child, 0)
    os.write(out, f"pid {child}\n".encode())
    libc.ptrace(SETOPTIONS, child, None, OPTIONS)
    libc.ptrace(CONT, child, None, None)
    calls = CALLS[platform.machine()][1]
    watch, ended = Watch(out, {calls["fsync"], calls["fdatasync"]}, float(os.environ.get(SYNC_TAKES) or 0)), 1
    watch.seen.add(child)
    while True:
        try:
            tid, status = os.waitpid(-1, EVERY_CHILD)
        except ChildProcessError:
            return ended
        if os.WIFSTOPPED(status):
            request, sent = watch.stopped(tid, status)
            libc.ptrace(request, tid, None, sent)
            continue
        watch.seen.discard(tid)
        if tid == child:
            ended = os.waitstatus_to_exitcode(status)
            ended = 128 - ended if ended < 0 else ended


def synced(journal: Path) -> tuple[int, dict[str, tuple[int, str]]]:
    """The process id of the last program the journal followed, and for every file by device and inode the bytes that
    are safe, WHOLE for a file written synchronously, with the path when `settle` wrote the line. A file written
    synchronously stays whole though `settle` saw it half written."""
    pid, sizes = 0, dict[str, tuple[int, str]]()
    for line in journal.read_text().splitlines():
        name, size, *path = line.split(" ", 2)
        if name == "pid":
            pid = int(size)
        elif path and sizes.get(name, (0, ""))[0] == WHOLE:
            sizes[name] = (WHOLE, path[0])
        elif sizes.get(name, (0, ""))[0] != WHOLE or path:
            sizes[name] = (int(size), path[0] if path else "")
    return pid, sizes


def files(folder: Path) -> list[tuple[Path, str, int]]:
    """Every file under the folder with its device and inode and its size; a file its program deleted while the
    folder was read is left out."""
    found = []
    for path in sorted(folder.rglob("*")):
        try:
            held = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(held.st_mode):
            found.append((path, f"{held.st_dev}:{held.st_ino}", held.st_size))
    return found


def settle(folder: Path, journal: Path) -> None:
    lines = [f"{name} {size} {path}\n" for path, name, size in files(folder)]
    with journal.open("a") as out:
        out.write("".join(lines))


def cut(folder: Path, journal: Path) -> dict[str, int]:
    """Take away what was not synced and return the bytes each file lost, by its path under the folder."""
    _, sizes = synced(journal)
    lost = dict[str, int]()
    for path, name, size in files(folder):
        safe, settled = sizes.get(name, (0, ""))
        if settled and settled != str(path) and safe != WHOLE:
            safe = 0
        if safe != WHOLE and size > safe:
            os.truncate(path, safe)
            lost[str(path.relative_to(folder))] = size - safe
    journal.write_text("")
    settle(folder, journal)
    return lost


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1]), sys.argv[2:]))
