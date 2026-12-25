"""Logs how much processor time each thread of the hub used, since all of them share the interpreter that answers claims."""

import os
import sys
import threading
from collections import Counter, defaultdict
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from time import monotonic, process_time

from scripts.events import request_counts

REPORT_S = 60.0
LEAST = 0.005


def used() -> dict[threading.Thread, float]:
    """The processor seconds of each live thread of this process, or none where the system keeps no such figures."""
    tick = os.sysconf("SC_CLK_TCK")
    spent: dict[threading.Thread, float] = {}
    for thread in threading.enumerate():
        with suppress(OSError):
            fields = Path(f"/proc/self/task/{thread.native_id}/stat").read_text().rsplit(")", 1)[1].split()
            spent[thread] = (int(fields[11]) + int(fields[12])) / tick
    return spent


class ThreadCost:
    def __init__(self) -> None:
        self._at, self._whole, self._used = monotonic(), process_time(), used()
        self._calls = dict(request_counts.CALLS)

    def report(self, loops: Mapping[str, threading.Thread]) -> None:
        """Once REPORT_S passed since the last lines, log the share of one core and the bus calls of each thread, a loop
        by its reactor and any other by its thread name, threads of one name added up. What threads that ended took is
        named ended."""
        span = monotonic() - self._at
        if span < REPORT_S:
            return
        before, whole_before, calls_before = self._used, self._whole, self._calls
        self._at, self._whole, self._used = monotonic(), process_time(), used()
        self._calls = dict(request_counts.CALLS)
        names = {thread: thread.name for thread in self._used} | {thread: name for name, thread in loops.items()}
        shares: defaultdict[str, float] = defaultdict(float)
        for thread, spent in self._used.items():
            shares[names[thread]] += (spent - before.get(thread, 0.0)) / span
        whole = (self._whole - whole_before) / span
        shares["ended"] = whole - sum(shares.values())
        listed = sorted(((share, name) for name, share in shares.items() if share >= LEAST), reverse=True)
        print(
            f"hub: processor {whole:.2f} of a core in {span:.0f} s: "
            + ", ".join(f"{name}={share:.2f}" for share, name in listed),
            file=sys.stderr,
        )
        callers = {thread.ident: name for thread, name in names.items()}
        calls: Counter[str] = Counter()
        for ident, count in self._calls.items():
            calls[callers.get(ident, "ended")] += count - calls_before.get(ident, 0)
        asked = ", ".join(f"{name}={count}" for name, count in calls.most_common() if count)
        print(f"hub: bus calls in {span:.0f} s: {asked or 'none'}", file=sys.stderr)
