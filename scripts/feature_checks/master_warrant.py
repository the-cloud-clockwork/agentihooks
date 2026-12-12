"""Live check of the master warrant gate: the installed build refuses a master note naming one incident and an
unwarranted master comment, passes warranted ones, offers the gate at enforce and holds it in the ledger write chain.
It prints one line per part and never reads a note or a comment of a running swarm."""

import sys
from collections.abc import Callable

from scripts.gates import catalog, master_warrant

ONE = "Restart hive one by hand because it stalled on 9 December"
TWICE = "Restart hive one by hand because it stalled on 9 December and 10 December"
IDLE = "Watching the queue"
CAUSE = "The cause is the stale lease, the restart log shows it"
HELD = "the master warrant gate holds: {part}"
LACKS = "FAIL: the master warrant gate lacks: {part}"
Part = tuple[str, Callable[[], bool]]


def chained() -> bool:
    """Whether the ledger write chain holds the gate inside the blocker protocol."""
    from scripts.swarm_ledger import api_service

    return isinstance(api_service.write_gate("live-check").inner.inner.inner, master_warrant.Gate)


PARTS: tuple[Part, ...] = (
    ("one incident refused", lambda: master_warrant.note_refusal(ONE) == master_warrant.ONE_INCIDENT),
    ("two incidents pass", lambda: master_warrant.note_refusal(TWICE) == ""),
    ("unwarranted comment refused", lambda: master_warrant.talk_refusal(IDLE) == master_warrant.TALK_NEEDS),
    ("proven cause passes", lambda: master_warrant.talk_refusal(CAUSE) == ""),
    ("enforce by default", lambda: catalog.defaults().get(master_warrant.NAME) == "enforce"),
    ("ledger write chain", chained),
)


def lines(parts: tuple[Part, ...] = PARTS) -> list[str]:
    """One line per part, failing where the build no longer holds it."""
    return [HELD.format(part=part) if held() else LACKS.format(part=part) for part, held in parts]


def main(parts: tuple[Part, ...] = PARTS) -> int:
    found = lines(parts)
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
