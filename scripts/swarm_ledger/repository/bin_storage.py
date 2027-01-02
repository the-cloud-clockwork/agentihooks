import json
import sys
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from itertools import batched
from typing import Any

from scripts.swarm_ledger import ledger_bin as domain
from scripts.swarm_ledger import ledger_life as life
from scripts.swarm_ledger import ledger_media, lock_timing, ports, request_metrics

from .sqlite import BEGIN, BEGIN_IMMEDIATE

TRASH, ARCHIVE, ACTIVE, PAUSED, RESTORED, CLOCK = "bin", "archive", "active", "paused", "restored", "clock"
PER_SLUG = (TRASH, ARCHIVE, ACTIVE, PAUSED, RESTORED)
MARKS = "SELECT slug, path, value FROM registry WHERE slug IN (?, ?, ?, ?, ?, ?)"
BEGAN, TURNED = "began", "turned"
TURN_MS = 20_000
PURGED_AT_ONCE = 10
ASKED = "asked for"
MISSING = object()


def _repository():
    from scripts.swarm_ledger import storage

    from . import legacy

    repository = storage.default()
    legacy.adopt_bin(repository)
    return repository


@contextmanager
def _transaction() -> Iterator[tuple[Any, Any]]:
    repository = _repository()
    with lock_timing.named("bin"), request_metrics.locked(domain.LOCK), repository.connect() as connection, connection:
        request_metrics.begin(connection, BEGIN_IMMEDIATE)
        yield repository, connection


@contextmanager
def _reading() -> Iterator[tuple[Any, Any]]:
    """A read snapshot of the shared repository that takes no writer lock."""
    repository = _repository()
    with repository.connect() as connection, connection:
        connection.execute(BEGIN)
        yield repository, connection


class Registers:
    """The registries of one write transaction."""

    def __init__(self, repository: Any, connection: Any) -> None:
        self.repository, self.connection = repository, connection
        self.held: dict[str, dict[str, Any]] = {}

    def __getitem__(self, name: str) -> dict[str, Any]:
        if name not in self.held:
            self.held[name] = self.repository.registry(name, self.connection)
        return self.held[name]

    def drop(self, slug: str, *names: str) -> bool:
        return any([self[name].pop(slug, MISSING) is not MISSING for name in names])

    def now(self) -> int:
        return self.repository.now(self.connection)

    def save(self) -> None:
        for name, values in self.held.items():
            self.repository.save_registry(self.connection, name, values)


@contextmanager
def _changing() -> Iterator[Registers]:
    with _transaction() as (repository, connection):
        registers = Registers(repository, connection)
        yield registers
        registers.save()


def _marks(connection: Any) -> life.Marks:
    found: dict[str, dict[str, int]] = {name: {} for name in (*PER_SLUG, CLOCK)}
    for name, key, value in connection.execute(MARKS, tuple(found)):
        at = json.loads(value)
        if isinstance(at, int):
            found[name][key] = at
        elif name == ACTIVE:
            found[name][key] = 0
    return life.Marks(
        trash=found[TRASH],
        archive=found[ARCHIVE],
        active=found[ACTIVE],
        paused=found[PAUSED],
        fresh=found[RESTORED],
        began=found[CLOCK].get(BEGAN),
    )


def _log(moves: Iterable[life.Move]) -> None:
    for move in moves:
        sys.stderr.write(f"ledger {move.slug} from {move.source} to {move.target}: {move.why}\n")


def clock() -> int:
    """The time of the store."""
    with _reading() as (repository, connection):
        return repository.now(connection)


def marks() -> life.Marks:
    with _reading() as (_, connection):
        return _marks(connection)


def standing() -> tuple[list[dict[str, Any]], life.Marks]:
    with _reading() as (repository, connection):
        return repository.summaries(connection), _marks(connection)


def _registry(name):
    from scripts.swarm_ledger import storage

    return storage.read_registry(_repository().directory, name)


def restored():
    return {k: v for k, v in _registry("restored").items() if isinstance(v, int)}


def entries():
    return {k: v for k, v in _registry("bin").items() if isinstance(v, int)}


def registries():
    return {"bin": _registry("bin"), "restored": _registry("restored")}


def delete(slug: str, now: int | None = None) -> None:
    with _changing() as registers:
        source = life.ARCHIVE if slug in registers[ARCHIVE] else life.HOME
        moved = slug not in registers[TRASH]
        registers[TRASH].setdefault(slug, registers.now() if now is None else now)
        registers.drop(slug, ARCHIVE, PAUSED)
    if moved:
        _log([life.Move(slug, source, life.TRASH, ASKED)])


def archive(slug: str, now: int | None = None) -> bool:
    with _changing() as registers:
        if slug in registers[TRASH] or slug in registers[ARCHIVE]:
            return False
        registers[ARCHIVE][slug] = registers.now() if now is None else now
        registers.drop(slug, PAUSED)
    _log([life.Move(slug, life.HOME, life.ARCHIVE, ASKED)])
    return True


def restore(slug: str, now: int | None = None) -> bool:
    with _changing() as registers:
        source = life.TRASH if slug in registers[TRASH] else life.ARCHIVE
        if not registers.drop(slug, TRASH, ARCHIVE):
            return False
        registers[RESTORED][slug] = registers.now() if now is None else now
        registers.drop(slug, PAUSED)
    _log([life.Move(slug, source, life.HOME, ASKED)])
    return True


def set_active(slug: str, on: bool, by: str, now: int | None = None) -> None:
    with _changing() as registers:
        now = registers.now() if now is None else now
        if on:
            registers[ACTIVE].setdefault(slug, now)
        elif registers.drop(slug, ACTIVE):
            registers[RESTORED][slug] = now
    sys.stderr.write(f"ledger {slug} active {'on' if on else 'off'} by {by}\n")


def begin(now: int) -> bool:
    """Whether this call set the clock's first moment."""
    if marks().began is not None:
        return False
    with _changing() as registers:
        if BEGAN in registers[CLOCK]:
            return False
        registers[CLOCK][BEGAN] = now
        stored = {row["slug"] for row in registers.repository.summaries(registers.connection)}
        first = [slug for slug in life.FIRST_ACTIVE if slug in stored]
        for slug in first:
            registers[ACTIVE].setdefault(slug, now)
    sys.stderr.write(f"ledger clock began at {now}, active: {', '.join(first) or 'none'}\n")
    return True


def claim(now: int) -> bool:
    """Whether this process does the clock's turn."""
    with _changing() as registers:
        if 0 <= now - registers[CLOCK].get(TURNED, 0) < TURN_MS:
            return False
        registers[CLOCK][TURNED] = now
        return True


def settle(states: Mapping[str, str | None], held: Collection[str], now: int) -> list[life.Move]:
    """Every due move but those of the held ledgers, in one transaction."""
    with _changing() as registers:
        rows = registers.repository.summaries(registers.connection)
        stored = _marks(registers.connection)
        paused = life.paused_since(rows, stored, states, now)
        due = life.due(rows, replace(stored, paused=paused), states, now)
        moves = [move for move in due if move.slug not in held]
        registers.held[PAUSED] = {**paused}
        for move in moves:
            registers.drop(move.slug, ARCHIVE, PAUSED)
            registers[ARCHIVE if move.target == life.ARCHIVE else TRASH][move.slug] = now
    _log(moves)
    return moves


def purge(now: int) -> list[life.Move]:
    """Every expired ledger deleted for good, few in one transaction."""
    due = life.expired(marks().trash, now)
    if not due:
        return []
    gone: list[life.Move] = []
    for batch in batched(due, PURGED_AT_ONCE):
        with _changing() as registers:
            expired = life.expired(registers[TRASH], now)
            leaving = [slug for slug in batch if slug in expired]
            for slug in leaving:
                registers.repository.purge(slug, registers.connection)
                registers.drop(slug, *PER_SLUG)
        for slug in leaving:
            ledger_media.purge(slug)
        ports.hooks().operator_words.forget(*leaving)
        moves = [life.Move(slug, life.TRASH, life.DELETED, life.EXPIRED) for slug in leaving]
        _log(moves)
        gone += moves
    return gone


def purge_expired(now: int | None = None) -> list[str]:
    return [move.slug for move in purge(clock() if now is None else now)]
