"""Logs how much processor time each thread of the hub used, since all of them share the interpreter that answers claims."""

import os
import sys
import threading
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from time import monotonic, process_time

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

    def report(self, loops: Mapping[str, threading.Thread]) -> None:
        """Once REPORT_S passed since the last line, log the share of one core each thread took, a loop by its reactor
        and any other by its thread name. What threads that ended took is named ended."""
        span = monotonic() - self._at
        if span < REPORT_S:
            return
        before, whole_before = self._used, self._whole
        self._at, self._whole, self._used = monotonic(), process_time(), used()
        names = {thread: name for name, thread in loops.items()}
        shares = {
            names.get(thread, thread.name): (spent - before.get(thread, 0.0)) / span
            for thread, spent in self._used.items()
        }
        whole = (self._whole - whole_before) / span
        shares["ended"] = whole - sum(shares.values())
        listed = sorted(((share, name) for name, share in shares.items() if share >= LEAST), reverse=True)
        print(
            f"hub: processor {whole:.2f} of a core in {span:.0f} s: "
            + ", ".join(f"{name}={share:.2f}" for share, name in listed),
            file=sys.stderr,
        )
