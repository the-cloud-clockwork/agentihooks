"""The hive each agent was placed on, kept in the hive credential store.

The hub, the controller and the ledger server write it. A member's own login neither reads nor writes that store, while
it may write the agent and execution records, so only this record proves which member runs an agent.
"""

import os
import sys
from functools import lru_cache
from threading import Lock
from typing import Any

from scripts.auth import switch
from scripts.events import state
from scripts.events.bus import StateConflict, StateStore
from scripts.hive import auth, both_stores, hive_state
from scripts.swarm import naming
from scripts.swarm.store import MASTER, RedisStore


def _credentials(store: RedisStore) -> StateStore:
    return hive_state.credentials(store.redis, auth.PREFIX)


def _key(slug: str) -> str:
    return f"placements.{slug}"


def _failures() -> tuple[type[BaseException], ...]:
    missed = both_stores.failures() if hive_state.CREDENTIALS in both_stores.buckets() else ()
    return (StateConflict, *state.unavailable(), *state.refused(), *missed)


def hive_of(store: RedisStore, slug: str, name: str) -> str | None:
    """The hive the agent was placed on, None when no placement names it."""
    placed: dict[str, str] = hive_state.read(both_stores.authority(_credentials(store)), _key(slug)) or {}
    return placed.get(name)


def place(store: RedisStore, slug: str, name: str, hive: str) -> None:
    """Record the agent's hive and drop the names the swarm no longer lists.

    A launch writes its agent's row before its placement, and the rows are listed after the record is read, so no
    placement another launch wrote meanwhile is dropped."""

    def placed(current: dict[str, str] | None) -> object:
        listed = store.listed(slug)
        kept = {agent: held for agent, held in (current or {}).items() if agent in listed}
        wanted = {**kept, name: hive}
        return hive_state.KEEP if wanted == current else wanted

    try:
        hive_state.amend(_credentials(store), _key(slug), placed)
    except _failures() as exc:
        lost = f"the placement of {name} in {slug} on {hive} was not recorded: {exc}"
        if switch.placements_enforced(os.environ):
            raise auth.HiveError(lost) from exc
        print(f"hive agent token: {lost}", file=sys.stderr)


def _self_started(redis: Any, member: str, name: str) -> bool:
    """Whether the name is a master and the member may start masters itself, with take-master or master up."""
    return naming.lane_of(name) == MASTER and member in auth.masters(redis)


@lru_cache(maxsize=4096)
def logged(member: str, slug: str, name: str) -> None:
    """Say once per process that only the agent's own record names the member."""
    print(
        f"hive agent token: no placement names the hive of {name} in {slug}, only its agent record names {member}; "
        f"{switch.PLACEMENTS_ENV}={switch.ENFORCE} refuses it",
        file=sys.stderr,
    )


@lru_cache(maxsize=4096)
def unsaid(member: str, slug: str, named: str) -> Lock:
    """A lock nobody releases: whoever takes it first says the refusal, once per process."""
    return Lock()


def refused(member: str, slug: str, named: str, placed: str | None) -> None:
    """Say once per process that the member is refused the agent's token."""
    if not unsaid(member, slug, named).acquire(blocking=False):
        return
    where = f"its placement names {placed}" if placed else "no placement names its hive"
    print(f"hive agent token: refused {member} the token of {named} in {slug}, {where}", file=sys.stderr)


def holds(store: RedisStore, member: str, slug: str, name: str) -> bool:
    """Whether the member runs the agent its record names it for; an unplaced one passes, logged, until enforced.

    A member may write any text as an agent's name in its record, so the log shows only a name the swarm gives."""
    placed = hive_of(store, slug, name)
    if placed == member:
        return True
    named = name if naming.NAME_RE.fullmatch(name) else "an agent with a malformed name"
    if placed is None:
        if _self_started(store.redis, member, name):
            return True
        if not switch.placements_enforced(os.environ):
            logged(member, slug, named)
            return True
    refused(member, slug, named, placed)
    return False


def settle(redis: Any, member: str, slug: str, name: str) -> None:
    """Record the member as the hive of a master it started itself, at that master's first token."""
    if not _self_started(redis, member, name):
        return
    store = RedisStore(redis)
    if hive_of(store, slug, name) is None:
        place(store, slug, name, member)
