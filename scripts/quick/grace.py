"""The operator's 300 second grace for the master of a quick swarm: the rule of scripts.swarm.operator_grace, read from
the times and his last word kept in the master's seat folder, because a quick swarm asks no store."""

import os
import time
from functools import partial
from pathlib import Path

from scripts.quick import paths, registry
from scripts.quick.layout import MASTER
from scripts.quick.member import Member

TYPED, WORKED, ANSWERED, HANDED = "typed", "worked", "answered", "handed"
WORD, UNSENT, STOOD = "word", "unsent", "unsent-stood"


def _file(folder: Path, moment: str) -> Path:
    return paths.seat_dir(folder, MASTER) / f"{moment}.at"


def _at(folder: Path, moment: str) -> int | None:
    try:
        return int(_file(folder, moment).read_text())
    except (OSError, ValueError):
        return None


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def keep(folder: Path, moment: str) -> None:
    """Keep now as the time the operator last typed to the master, it last worked, it answered him or its handoff was
    accepted. The first turn that ends after his message is the answer to it."""
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    if moment == ANSWERED and (_at(folder, ANSWERED) or 0) >= (_at(folder, TYPED) or 1):
        return
    atomic_write(_file(folder, moment), str(_now_ms()))


def keep_word(folder: Path, word: str) -> None:
    """Keep his last keep going or handoff word to the master, with its time."""
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    atomic_write(_file(folder, WORD), f"{_now_ms()} {word}")


def held(folder: Path) -> bool:
    """Whether the operator typed to the master inside the grace, the answer to his last message still runs, or text he
    has not sent stands in its input line or was found gone inside the grace."""
    from scripts.swarm import idle, operator_grace, unsent

    swarm = registry.load(folder)
    seat = swarm.seat(MASTER) if swarm else None
    standing = seat is not None and unsent.stands(seat.pane_id, os.environ, "")
    sent = (_at(folder, TYPED) or 0) > (_at(folder, UNSENT) or 0)
    unsent.restart(standing, sent, _file(folder, STOOD), partial(keep, folder, UNSENT))
    if _now_ms() < operator_grace.unsent_until(_at(folder, UNSENT)):
        return True
    typed = _at(folder, TYPED)
    if typed is None:
        return False
    beat = {"state": idle.WORKING, "at": max(typed, _at(folder, WORKED) or 0)}
    word = idle.said(paths.read_text(_file(folder, WORD)))
    return _now_ms() < operator_grace.released_at(typed, _at(folder, ANSWERED), beat, word=word)


def withdrawn(folder: Path) -> bool:
    """Whether his keep going took back the master's accepted handoff, until his handoff word makes it count again."""
    from scripts.swarm import idle, operator_grace

    at, word = idle.said(paths.read_text(_file(folder, WORD)))
    return word == idle.KEEP and operator_grace.withdraws(at, _at(folder, HANDED))


def holds(found: Member | None) -> bool:
    """Whether the member is the master of its quick swarm and the operator still talks to it."""
    return found is not None and found.seat.seat == MASTER and held(found.folder)
