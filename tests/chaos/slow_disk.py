"""Runs a program as on a slow drive: `python -m tests.chaos.slow_disk SECONDS COUNTS PROGRAM ARG...` holds the calling
thread for SECONDS at every fsync, fdatasync and open for synchronous writing, and adds a byte to COUNTS for each.

The other threads run on meanwhile, so syncs of several threads overlap as they do on a drive with more than one slot.
The process id of the program is written beside COUNTS, in a file named after the process id of this one.
"""

import heapq
import os
import signal
import sys
import time
from pathlib import Path

from tests.chaos import disk

POLL_S = 0.0003


def pid_file(counts: Path, tracer: int) -> Path:
    return counts.with_name(f"program-of-{tracer}")


class Held(disk.Watch):
    """Counts each sync and tells the loop to hold the thread that made it."""

    def __init__(self, counts: int, syncs: set[int]) -> None:
        super().__init__(counts, syncs)
        self.hold = False

    def note(self, tid: int, descriptor: int, whole: bool) -> None:
        os.write(self.journal, b".")
        self.hold = True


def run(seconds: float, counts: Path, argv: list[str]) -> int:
    out = os.open(counts, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    child = os.fork()
    if child == 0:
        disk.become(argv)
    for sent in disk.PASSED_ON:
        signal.signal(sent, lambda number, _frame: os.kill(child, number))
    os.waitpid(child, 0)
    pid_file(counts, os.getpid()).write_text(f"{child}\n")
    disk.libc.ptrace(disk.SETOPTIONS, child, None, disk.OPTIONS)
    disk.libc.ptrace(disk.CONT, child, None, None)
    calls = disk.CALLS[os.uname().machine][1]
    watch, ended = Held(out, {calls["fsync"], calls["fdatasync"]}), 1
    watch.seen.add(child)
    held: list[tuple[float, int, int, int]] = []
    while True:
        while held and held[0][0] <= time.monotonic():
            _, tid, request, sent = heapq.heappop(held)
            disk.libc.ptrace(request, tid, None, sent)
        try:
            tid, status = os.waitpid(-1, disk.EVERY_CHILD | os.WNOHANG)
        except ChildProcessError:
            return ended
        if not tid:
            time.sleep(POLL_S)
        elif os.WIFSTOPPED(status):
            watch.hold = False
            request, sent = watch.stopped(tid, status)
            until = time.monotonic() + (seconds if watch.hold else 0)
            heapq.heappush(held, (until, tid, request, sent))
        else:
            watch.seen.discard(tid)
            if tid == child:
                ended = os.waitstatus_to_exitcode(status)
                ended = 128 - ended if ended < 0 else ended


if __name__ == "__main__":
    sys.exit(run(float(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]))
