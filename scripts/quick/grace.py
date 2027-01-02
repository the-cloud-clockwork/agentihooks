"""The operator's 300 second grace for the master of a quick swarm: the rule of scripts.swarm.operator_grace, read from
the times and his last word kept in the master's seat folder, because a quick swarm asks no store."""

import os
import subprocess
import time
from functools import partial
from pathlib import Path

from scripts.quick import paths, registry
from scripts.quick.layout import MASTER
from scripts.quick.member import Member

TYPED, WORKED, ANSWERED, HANDED = "typed", "worked", "answered", "handed"
WORD, UNSENT, STOOD = "word", "unsent", "unsent-stood"
REASON, COMPACTED = "reason", "compacted"


def _file(folder: Path, moment: str) -> Path:
    return paths.seat_dir(folder, MASTER) / f"{moment}.at"


def _at(folder: Path, moment: str) -> int | None:
    try:
        return int(_file(folder, moment).read_text())
    except (OSError, ValueError):
        return None


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def keep(folder: Path, moment: str, words: str = "") -> None:
    from hooks.secrets import scan
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    if moment == ANSWERED and (_at(folder, ANSWERED) or 0) >= (_at(folder, TYPED) or 1):
        return
    if moment == TYPED:
        clean = "".join(char if char.isprintable() else " " for char in words)
        text = "[message omitted]" if scan(words, mode="strict") else " ".join(clean.split())[:500]
        atomic_write(_file(folder, "message"), text)
    atomic_write(_file(folder, moment), str(_now_ms()))


def keep_word(folder: Path, word: str) -> None:
    """Keep his last keep going or handoff word to the master, with its time."""
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    atomic_write(_file(folder, WORD), f"{_now_ms()} {word}")


def keep_reason(folder: Path, reason: str) -> None:
    """Keep the reason a handoff of the master was asked for, beside ``HANDED``; empty when none was given."""
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    atomic_write(_file(folder, REASON), reason)


def note_compaction(folder: Path) -> str | None:
    """Withdraw, by code, a held handoff of the master that was asked for the context limit, now its own session
    was really compacted: its limit counts again from this session's new size. None when nothing eligible is
    held; a compaction never withdraws a handoff the operator ordered himself or asked for quota. His last word
    wins: once it is a handoff order, whatever reason the command carried, nothing here withdraws it."""
    from scripts.swarm import idle, operator_grace
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    handed = _at(folder, HANDED)
    if handed is None or paths.read_text(_file(folder, REASON)) != operator_grace.RECYCLE_REASON:
        return None
    if idle.said(paths.read_text(_file(folder, WORD)))[1] == idle.HANDOFF:
        return None
    atomic_write(_file(folder, COMPACTED), str(_now_ms()))
    return (
        "the handoff asked for the context limit is withdrawn: you stay as master, and the limit counts again "
        "from this session's new size"
    )


def _notice(folder: Path, seat: registry.Seat, text: str) -> None:
    """Write the reason of a hold into the pane once; a pane that cannot be told changes nothing of the hold."""
    from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
    from scripts import herdr_host
    from scripts.quick import tick

    target = paths.seat_dir(folder, MASTER) / "hold-notice.txt"
    notice = f"{_at(folder, HANDED)}:{_at(folder, TYPED)}\n{text}"
    if paths.read_text(target) == notice:
        return
    try:
        if tick.tell(folder, seat, tick.LiveHerdr(dict(os.environ)), text) == "room":
            target.write_text(notice)
    except (OSError, subprocess.SubprocessError, herdr_host.HerdrError) as error:
        log("quick master hold notice not told", {"error": str(error)})


def held(folder: Path) -> bool:
    from scripts.swarm import idle, operator_grace, unsent

    swarm = registry.load(folder)
    seat = swarm.seat(MASTER) if swarm else None
    standing = seat is not None and unsent.stands(seat.pane_id, os.environ, "")
    sent = (_at(folder, TYPED) or 0) > (_at(folder, UNSENT) or 0)
    unsent.restart(standing, sent, _file(folder, STOOD), partial(keep, folder, UNSENT))
    now = _now_ms()
    draft = now < operator_grace.unsent_until(_at(folder, UNSENT))
    typed = _at(folder, TYPED)
    pending = seat is not None and seat.state == registry.PENDING and not withdrawn(folder)
    handed = (_at(folder, HANDED) or 0) if pending else 0
    answered = _at(folder, ANSWERED) or 0
    until = 0
    if typed is not None:
        beat = {"state": idle.WORKING, "at": max(typed, _at(folder, WORKED) or 0)}
        word = idle.said(paths.read_text(_file(folder, WORD)))
        until = (
            typed + operator_grace.GRACE_MS
            if handed >= typed > answered
            else operator_grace.released_at(typed, answered, beat, word=word)
        )
    holding = draft or now < until
    if holding and pending and seat is not None:
        unanswered = typed is not None and typed > max(handed, answered)
        reason = "unsent text or its five minute grace" if draft else "the five minute typing or answer grace"
        if unanswered:
            words = paths.read_text(_file(folder, "message")) or f"message typed at {typed}"
            reason = f"unanswered operator message: {words}. Answer it before handing off."
        if handed and now - handed > 900_000:
            _notice(folder, seat, f"Quick master handoff held over 15 minutes: {reason}")
        elif unanswered and typed is not None and now >= typed + operator_grace.GRACE_MS:
            _notice(folder, seat, f"Quick master handoff held for an {reason}")
    return holding


def withdrawn(folder: Path) -> bool:
    """Whether his keep going, or the confirmed compaction of the master's own session after a handoff asked for
    the context limit, took back the master's accepted handoff, until his handoff word makes it count again. His
    last word wins: a compaction withdraws nothing once his last word is a handoff order, whatever reason the
    command carried."""
    from scripts.swarm import idle, operator_grace

    at, word = idle.said(paths.read_text(_file(folder, WORD)))
    handed = _at(folder, HANDED)
    by_word = word == idle.KEEP and operator_grace.withdraws(at, handed)
    reason = paths.read_text(_file(folder, REASON))
    by_compaction = (
        word != idle.HANDOFF
        and reason == operator_grace.RECYCLE_REASON
        and operator_grace.withdraws(_at(folder, COMPACTED) or 0, handed)
    )
    return by_word or by_compaction


def holds(found: Member | None) -> bool:
    """Whether the member is the master of its quick swarm and the operator still talks to it."""
    return found is not None and found.seat.seat == MASTER and held(found.folder)
