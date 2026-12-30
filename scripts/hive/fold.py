"""The one place that shows a hive's masters member, a member of its own to placement and the hub, inside its hive."""

from collections import Counter
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from scripts.events import state
from scripts.hive import auth


@dataclass
class _Run:
    """The clients one run was refused the links with; ``lock`` holds a second reader until the first is answered."""

    refused: dict[int, Any] = field(default_factory=dict)
    lock: Lock = field(default_factory=Lock)


_RUN: ContextVar[_Run | None] = ContextVar("hive_fold_run", default=None)


@contextmanager
def one_refusal() -> Generator[None]:
    """Ask a store that refuses the links once per client until the block ends. Never for the life of a process: the
    store can name a timeout a refusal, and a service would then hide links its login may read."""
    token = _RUN.set(_Run())
    try:
        yield
    finally:
        _RUN.reset(token)


def links(client: Any) -> dict[str, str]:
    """The hive of each masters member, by the member's id; none for a login that may not read the links."""
    run = _RUN.get() or _Run()
    with run.lock:
        if id(client) in run.refused:
            return {}
        try:
            return auth.parts(client)
        except state.refused():
            run.refused[id(client)] = client
            return {}


def among(parts: Mapping[str, str], hives: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The links to the given hives. A member whose hive is not among them has no entry and shows as a hive of its
    own."""
    listed = {str(hive["id"]) for hive in hives}
    return {part: hive for part, hive in parts.items() if hive in listed}


def owners(client: Any, hives: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The hive to show each masters member in, by the member's id, for the given hives. Every member shows as a hive
    of its own for a login that may not read the links."""
    return among(links(client), hives)


def titled(
    hives: Iterable[Mapping[str, Any]], inside: Mapping[str, str] | None = None
) -> Iterator[tuple[Mapping[str, Any], str, str]]:
    """Each hive record with the subject and the title a finding about it carries: a masters member's title names its
    hive and its subject starts with that hive's id."""
    listed, inside = list(hives), inside or {}
    names = {hive["id"]: hive["name"] for hive in listed}
    for hive in listed:
        if (own := inside.get(hive["id"])) is None:
            yield hive, hive["id"], f"Hive {hive['name']}"
        else:
            yield hive, f"{own}/{hive['id']}", f"The masters member {hive['name']} of hive {names[own]}"


def summed(counted: Mapping[str, Mapping[str, int]], inside: Mapping[str, str]) -> dict[str, dict[str, int]]:
    """Agent counts by hive and harness, those of each masters member added to its hive."""
    found: dict[str, Counter[str]] = {}
    for hive, counts in counted.items():
        found.setdefault(inside.get(hive, hive), Counter()).update(counts)
    return {hive: dict(counts) for hive, counts in found.items()}
