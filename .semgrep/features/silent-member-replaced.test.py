from collections.abc import Callable
from pathlib import Path
from typing import Any

UNRESPONSIVE = "unresponsive"
BUSY = "busy"
Force = Callable[[Path, str], str]


def measure(folder: Path, seat: Any, now: float, panes: Any) -> Any: ...


def handoff(folder: Path, reading: Any, now: float) -> str: ...


# ok: feature-silent-member-replaced
def replace(folder: Path, seat: Any, panes: Any, now: float, force: Force) -> str:
    reading = measure(folder, seat, now, panes)
    if reading.state != UNRESPONSIVE:
        return ""
    handoff(folder, reading, now)
    outcome = force(folder, seat.seat)
    return f"replaced-{outcome}"


class Unmeasured:
    # ruleid: feature-silent-member-replaced
    def replace(folder: Path, seat: Any, panes: Any, now: float, force: Force) -> str:
        outcome = force(folder, seat.seat)
        return f"replaced-{outcome}"


class BusyToo:
    # ruleid: feature-silent-member-replaced
    def replace(folder: Path, seat: Any, panes: Any, now: float, force: Force) -> str:
        reading = measure(folder, seat, now, panes)
        if reading.state == BUSY:
            return ""
        handoff(folder, reading, now)
        outcome = force(folder, seat.seat)
        return f"replaced-{outcome}"


class NoHandoff:
    # ruleid: feature-silent-member-replaced
    def replace(folder: Path, seat: Any, panes: Any, now: float, force: Force) -> str:
        reading = measure(folder, seat, now, panes)
        if reading.state != UNRESPONSIVE:
            return ""
        outcome = force(folder, seat.seat)
        return f"replaced-{outcome}"
