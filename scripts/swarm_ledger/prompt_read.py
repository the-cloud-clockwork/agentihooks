import json
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from scripts.swarm_ledger import ledger_gate, storage
from scripts.swarm_ledger.repository import gate_read, sqlite

_REPOSITORY = cast(Any, sqlite)
_STORAGE = cast(Any, storage)
_GATE = cast(Any, ledger_gate)

Focus = tuple[Path, str, tuple[str, ...]]


def _named(connection: Any, slug: str, keys: tuple[str, ...], seen: dict[str, Any]) -> dict[str, Any]:
    rows: dict[str, tuple[Any, ...]] = {}
    events: list[dict[str, object]] | None = None
    for key in keys:
        if key not in seen:
            seen[key] = _REPOSITORY.fetched(connection, slug, (_REPOSITORY.key_parts(key),))
        found, history = seen[key]
        rows.update(found)
        if history is not None:
            events = history
    return cast(dict[str, Any], _REPOSITORY.assembled(slug, rows, events))


def _gate(connection: Any, slug: str, name: str, seen: dict[str, Any]) -> dict[str, Any] | None:
    found = gate_read.snapshot(connection, slug, name)
    if found is None:
        return None
    state, values = found
    state["_meta"]["events"] = [event for value in values if (event := json.loads(value)).get("by") == "operator"]
    flags = {
        collection: sqlite.item_fields(connection, slug, collection, ledger_gate.CLOSED_FLAGS)
        for collection in ledger_gate.CLOSING
    }
    if _GATE.closed(flags):
        return None
    targets = ledger_gate.task_targets(state["_meta"], name)
    if targets:
        collection = targets[0].partition("/")[0]
        state[collection] = _named(connection, slug, targets, seen).get(collection, [])
    return state


def read_prompt(
    directory: Path, slug: str, name: str, focus: tuple[str, ...]
) -> tuple[dict[str, Any] | None, dict[str, Any] | Exception | None]:
    with _REPOSITORY.read_only(_STORAGE.store(directory)) as connection:
        if connection is None:
            return None, None
        try:
            with connection:
                connection.execute(sqlite.BEGIN)
                seen: dict[str, Any] = {}
                gate = _gate(connection, slug, name, seen)
                try:
                    intent: dict[str, Any] | Exception | None = _named(connection, slug, focus, seen) if focus else None
                except Exception as error:
                    intent = error
        except (sqlite3.OperationalError, sqlite.Missing):
            return None, None
    return gate, intent


@dataclass
class PromptRead:
    pending: Callable[[], Focus | None]
    binding: tuple[Path, str, str] | None = None
    focus: Focus | None = None
    state: dict[str, Any] | None = None
    intent: dict[str, Any] | Exception | None = None

    def gate(self, directory: Path, slug: str, name: str) -> dict[str, Any] | None:
        binding = directory, slug, name
        if self.binding != binding:
            focus = self.pending()
            self.focus = focus if focus and focus[:2] == (directory, slug) else None
            self.state, self.intent = read_prompt(directory, slug, name, self.focus[2] if self.focus else ())
            self.binding = binding
        return self.state

    def refocus(self, directory: Path, slug: str, keys: tuple[str, ...]) -> tuple[bool, dict[str, Any] | None]:
        shared = self.focus == (directory, slug, keys)
        if isinstance(self.intent, Exception):
            if shared:
                raise self.intent
            return False, None
        return shared, self.intent


CURRENT: ContextVar[PromptRead | None] = ContextVar("prompt_ledger_read", default=None)


@contextmanager
def one_prompt(pending: Callable[[], Focus | None]) -> Generator[None]:
    token = CURRENT.set(PromptRead(pending))
    try:
        yield
    finally:
        CURRENT.reset(token)
