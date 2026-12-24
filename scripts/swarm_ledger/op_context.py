"""The op context a ledger module the core dispatches an op to by name receives: what an op reads and writes of
one sync.

``ledger_core.Context`` is the one concrete class. This module imports nothing of the ledger, so every op module
names the type without an import cycle: the core imports the op modules, and they import this."""

from collections.abc import Callable, Collection
from typing import Any, Concatenate, Protocol, runtime_checkable


@runtime_checkable
class OpContext(Protocol):
    """One sync as the ops of a ledger module the core dispatches by name see it: the registered modules of
    ``ledger_core.EXTENSION_OPS``, the agent and artifact op families, the sync kinds and the thread ops, and the
    core itself. The clock, the revision being written, the stamps, the events recorded so far, the refusals, the
    file ids an artifact op dropped or left unstored, the ledger's meta record and slug, and whether the document
    changed without an event. ``record`` takes who acted, the kind of the event and its target, then every further
    field of the event by name."""

    at: int
    rev: int
    events: list[dict[str, Any]]
    refused: list[str]
    dropped: list[str]
    unstored: set[str]
    meta: dict[str, Any]
    slug: str
    dirty: bool
    stamps: dict[str, dict[str, Any]]
    record: Callable[Concatenate[str, str, str, ...], None]

    def author(self, name: str) -> str: ...

    def stamp(self, path: str, by: str) -> None: ...


class WriteGate(Protocol):
    """One gate of a ledger write: ``apply`` runs under the ledger's lock, ``publish`` after the write committed."""

    def apply(self, doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply: Callable[..., bool]) -> bool: ...

    def publish(self, rejected: Collection[str]) -> None: ...
