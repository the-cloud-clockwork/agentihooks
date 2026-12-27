"""The time the operator last typed to an agent, his last keep going or handoff word to it and when text he has not
sent last stood in a master's input line, kept in files on the agent's machine until the store has them.

A prompt hook writes the file before it asks the store for anything, so message servers that do not answer never lose
the time; every later hook call and hive heartbeat sends what the store has not taken yet. The hooks also keep which
pane a master runs in. No hook reads that pane: the hive heartbeat does, and whoever asks whether the master may leave.
"""

import json
import os
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any

from scripts.swarm import idle

TYPED, SENT = ".typed", ".sent"
ANY = "operator-typed.at"
WORD, WORD_SENT = ".word", ".word-sent"
HANDED, ANSWERED = ".handed", ".answered"
PANE, UNSENT, UNSENT_SENT, STOOD = ".pane", ".unsent", ".unsent-sent", ".unsent-stood"
PHONE, PHONE_SENT = ".phone", ".phone-sent"
NOT_STORED = "the time the operator typed to {name} is not in the store"


def _home() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / "swarm"


def _file(slug: str, name: str, kind: str) -> Path:
    return _home() / slug / "typed" / f"{name}{kind}"


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def _read(path: Path) -> int | None:
    try:
        return int(_text(path))
    except ValueError:
        return None


def _write(path: Path, kept: int | str) -> None:
    from scripts.swarm_ledger.ledger_files import atomic_write  # pyright: ignore[reportUnknownVariableType]

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, str(kept))


def keep(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the time the operator last typed to ``name`` on this machine."""
    _write(_file(slug, name, TYPED), at)


def last(slug: str, name: str) -> int | None:
    """The time kept on this machine, None when the agent runs elsewhere or he never typed to it."""
    return _read(_file(slug, name, TYPED))


def keep_any(at: int) -> None:
    """Keep ``at`` as the time the operator last typed in any session of this machine, of a swarm or not."""
    _write(_home().parent / ANY, at)


def last_any() -> int | None:
    """When he last typed in any session of this machine, None when no time was kept here."""
    return _read(_home().parent / ANY)


def keep_handed(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the time a handoff of ``name`` was accepted on this machine."""
    _write(_file(slug, name, HANDED), at)


def handed(slug: str, name: str) -> int | None:
    """When a handoff of ``name`` was last accepted on this machine."""
    return _read(_file(slug, name, HANDED))


def keep_answered(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the answer of ``name`` to his last message: the end of the first turn after it. A later turn
    began with a cron, a delivery or a notification and changes nothing."""
    typed = last(slug, name)
    if typed is not None and (answered(slug, name) or 0) < typed:
        _write(_file(slug, name, ANSWERED), at)


def answered(slug: str, name: str) -> int | None:
    """When the first turn of ``name`` after a message of his ended on this machine."""
    return _read(_file(slug, name, ANSWERED))


def keep_phone(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the time he last typed to ``name`` while its session ran with Remote Control."""
    _write(_file(slug, name, PHONE), at)


def last_phone(slug: str, name: str) -> int | None:
    """The time ``keep_phone`` kept on this machine."""
    return _read(_file(slug, name, PHONE))


def keep_word(slug: str, name: str, word: idle.Word) -> None:
    """Keep his last keep going or handoff word to ``name``, with its time, on this machine."""
    _write(_file(slug, name, WORD), f"{word[0]} {word[1]}")


def last_word(slug: str, name: str) -> idle.Word:
    """The word kept on this machine; no word when the agent runs elsewhere or he said neither."""
    return idle.said(_text(_file(slug, name, WORD)))


def keep_pane(slug: str, name: str, pid: int, pane: str, socket: str) -> None:
    """Keep the process and the pane of ``name`` on this machine, so its input line can be read here."""
    path, seat = _file(slug, name, PANE), json.dumps([pid, pane, socket])
    if _text(path) != seat:
        _write(path, seat)


def _look(slug: str, name: str) -> None:
    """Keep now as the last time his unsent text stood in the input line of ``name``, when it stands there or went away
    unsent since the last look, and the process of that pane still lives on this machine."""
    from scripts.swarm import unsent

    path = _file(slug, name, PANE)
    try:
        pid, pane, socket = json.loads(_text(path))
    except ValueError:
        return
    if not Path("/proc", str(pid)).exists():
        path.unlink(missing_ok=True)
        return
    environ = {**os.environ, **({"HERDR_SOCKET_PATH": socket} if socket else {})}
    standing = unsent.stands(pane, environ, slug)
    sent = (last(slug, name) or 0) > (_read(_file(slug, name, UNSENT)) or 0)
    kept = partial(_write, _file(slug, name, UNSENT), time.time_ns() // 1_000_000)
    unsent.restart(standing, sent, _file(slug, name, STOOD), kept)


def last_unsent(slug: str, name: str) -> int | None:
    """When text he has not sent last stood in the input line of ``name`` or was first found gone, read now where its
    pane is on this machine; None when none was seen here."""
    _look(slug, name)
    return _read(_file(slug, name, UNSENT))


def _send_kept(
    redis: Any, slug: str, name: str, kind: str, sent: str, write: Callable[[Any, str, str, int], None]
) -> None:
    at = _read(_file(slug, name, kind))
    if at is None or at == _read(_file(slug, name, sent)):
        return
    write(redis, slug, name, at)
    _write(_file(slug, name, sent), at)


def _send_word(redis: Any, slug: str, name: str) -> None:
    word = last_word(slug, name)
    if word == idle.NO_WORD or word == idle.said(_text(_file(slug, name, WORD_SENT))):
        return
    idle.order(redis, slug, name, word)
    if word[1] == idle.KEEP:
        from scripts.swarm import operator_grace
        from scripts.swarm.store import RedisStore

        operator_grace.take_back(RedisStore(redis), slug, name, time.time_ns() // 1_000_000)
    _write(_file(slug, name, WORD_SENT), f"{word[0]} {word[1]}")


def send(redis: Any, slug: str, name: str, typed: int = 0) -> None:
    """Write the kept word and time to the store unless the store already took them; ``typed`` stands in for a time
    whose file could not be written."""
    _send_word(redis, slug, name)
    _send_kept(redis, slug, name, UNSENT, UNSENT_SENT, idle.wrote)
    _send_kept(redis, slug, name, PHONE, PHONE_SENT, idle.phoned)
    kept = last(slug, name)
    at = max(kept or 0, typed)
    if not at or at == _read(_file(slug, name, SENT)):
        return
    idle.prompted(redis, slug, name, at)  # pyright: ignore[reportUnknownMemberType]
    _write(_file(slug, name, SENT), at)


def _refusals() -> tuple[type[Exception], ...]:
    from scripts.events.bus import StateConflict, StateRefused
    from scripts.inbox.seats import SeatError
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import SwarmError

    return StoreError, SwarmError, SeatError, StateConflict, StateRefused


def _read_kept(slug: str, name: str) -> None:
    """Raise the error of a file of ``name`` that cannot be read, which every reader here takes for an empty one."""
    for kind in (TYPED, WORD, UNSENT, PHONE, PANE):
        with suppress(FileNotFoundError):
            _file(slug, name, kind).read_text(encoding="utf-8")


def resend(redis: Any) -> None:
    """Look into the input line of every master on this machine and send every time kept here that the store has not
    taken. A master the store refuses, or one of whose files fails, is written to the log with the reason and never
    keeps back a later one; the step then fails as a refusal that names each of them. A store that does not answer
    ends the step at once."""
    from scripts.storage.errors import StoreGone, StoreRefused, StoreSilent

    refused: StoreRefused | None = None
    kept = ((path, kind) for kind in (TYPED, PANE) for path in _home().glob(f"*/typed/*{kind}"))
    for slug, name in sorted({(path.parents[1].name, path.name.removesuffix(kind)) for path, kind in kept}):
        for step in (partial(_look, slug, name), partial(send, redis, slug, name), partial(_read_kept, slug, name)):
            try:
                step()
            except (StoreGone, StoreSilent, ConnectionError, TimeoutError):
                raise
            except (OSError, UnicodeError, *_refusals()) as error:
                local = isinstance(error, (OSError, UnicodeError))
                failed = f"a file kept here for {name} failed" if local else NOT_STORED.format(name=name)
                reason = f"{type(error).__name__}: {error}"
                print(f"hive typed time: {failed} ({reason}); the next pass tries again", file=sys.stderr)
                refused = refused or (error if isinstance(error, StoreRefused) else StoreRefused(reason))
                refused.add_note(failed)
    if refused is not None:
        raise refused
