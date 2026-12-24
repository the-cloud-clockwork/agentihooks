"""The time the operator last typed to an agent and his last keep going or handoff word to it, kept in files on the
agent's machine until the store has them.

A prompt hook writes the file before it asks the store for anything, so message servers that do not answer never lose
the time; every later hook call and hive heartbeat sends what the store has not taken yet.
"""

import time
from pathlib import Path
from typing import Any

from scripts.swarm import idle

TYPED, SENT = ".typed", ".sent"
WORD, WORD_SENT = ".word", ".word-sent"
HANDED, ANSWERED = ".handed", ".answered"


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


def keep_handed(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the time a handoff of ``name`` was accepted on this machine."""
    _write(_file(slug, name, HANDED), at)


def handed(slug: str, name: str) -> int | None:
    """When a handoff of ``name`` was last accepted on this machine."""
    return _read(_file(slug, name, HANDED))


def keep_answered(slug: str, name: str, at: int) -> None:
    """Keep ``at`` as the end of a turn of ``name``, once the operator typed to it on this machine."""
    if last(slug, name) is not None:
        _write(_file(slug, name, ANSWERED), at)


def answered(slug: str, name: str) -> int | None:
    """When the last turn of ``name`` ended on this machine."""
    return _read(_file(slug, name, ANSWERED))


def keep_word(slug: str, name: str, word: idle.Word) -> None:
    """Keep his last keep going or handoff word to ``name``, with its time, on this machine."""
    _write(_file(slug, name, WORD), f"{word[0]} {word[1]}")


def last_word(slug: str, name: str) -> idle.Word:
    """The word kept on this machine; no word when the agent runs elsewhere or he said neither."""
    return idle.said(_text(_file(slug, name, WORD)))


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
    kept = last(slug, name)
    at = max(kept or 0, typed)
    if not at or at == _read(_file(slug, name, SENT)):
        return
    idle.prompted(redis, slug, name, at)  # pyright: ignore[reportUnknownMemberType]
    _write(_file(slug, name, SENT), at)


def resend(redis: Any) -> None:
    """Send every time kept on this machine that the store has not taken; a refusal of one never keeps back another,
    and names each agent whose time is missing."""
    from scripts.storage.errors import StoreError

    refused: StoreError | None = None
    for path in sorted(_home().glob(f"*/typed/*{TYPED}")):
        name = path.name.removesuffix(TYPED)
        try:
            send(redis, path.parents[1].name, name)
        except StoreError as error:
            refused = refused or error
            refused.add_note(f"the time the operator typed to {name} is not in the store")
    if refused is not None:
        raise refused
