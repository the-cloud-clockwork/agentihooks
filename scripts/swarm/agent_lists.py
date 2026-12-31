"""The agents of every swarm for a count that must not stop on one broken swarm. A list that cannot be read answers with
the last good one this process read; a swarm with none is named unread, and its reader counts the processes of the hive
in its place. A hive whose process report cannot be read counts as full. A store that is down still raises, because an
outage never reads as no agents."""

import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, cast

from scripts.storage.errors import BadValue, LoginMalformed, StoreRefused
from scripts.swarm import seat_classes
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmError, Unreachable

BROKEN = (SwarmError, StoreRefused, BadValue, KeyError, ValueError, TypeError, AttributeError)
WHOLE_STORE = (Unreachable, LoginMalformed)
ENDED = ("finished", "ended")
_KEPT: dict[str, list[AgentRecord]] = {}
_SAID: dict[str, dict[str, str]] = {}


@dataclass(frozen=True)
class Listed:
    """The agents of each swarm that has a list, read now or kept, with the error of each swarm whose list is kept and of
    each that has none."""

    rows: dict[str, list[AgentRecord]] = field(default_factory=dict[str, list[AgentRecord]])
    kept: dict[str, str] = field(default_factory=dict[str, str])
    unread: dict[str, str] = field(default_factory=dict[str, str])

    @property
    def agents(self) -> list[AgentRecord]:
        return [agent for rows in self.rows.values() for agent in rows]


def everywhere(slugs: Iterable[str], read: Callable[[str], list[AgentRecord]]) -> Listed:
    """The agents ``read`` lists for each swarm, a broken list replaced by the last good one."""
    found = Listed()
    for slug in slugs:
        try:
            found.rows[slug] = read(slug)
        except BROKEN as exc:
            if isinstance(exc, WHOLE_STORE):
                raise
            error = f"{type(exc).__name__}: {exc}"
            kept = _KEPT.get(slug)
            if kept is None:
                found.unread[slug] = error
                continue
            found.rows[slug], found.kept[slug] = list(kept), error
            live = sum(agent.state not in ENDED for agent in kept)
            say(slug, "", f"the {live} live agents of its last good list", error)
        else:
            _keep(slug, found.rows[slug])
    return found


def _keep(slug: str, agents: list[AgentRecord]) -> None:
    _KEPT[slug] = list(agents)
    _SAID.pop(slug, None)


def unlisted(redis: Any, hive: str, found: Listed, full: int) -> int:
    """How many agents ``hive`` counts beside the listed ones while a list cannot be read: the processes it reports
    that no listed agent claims, which also finds the agents started after a kept list was read. When it reports none
    at all, ``full`` for a swarm with no list and nothing beside a kept one. ``full`` too for a report that cannot be
    read."""
    if not found.unread and not found.kept:
        return 0
    report, readable = processes(redis, hive)
    if report is None:
        count, used = full if found.unread or not readable else 0, f"all {full} places"
    else:
        count = _unclaimed(report, found.agents, on_logins(RedisStore(redis), found))
        used = f"the {count} processes beside the listed agents"
    for slug, error in {**found.unread, **(found.kept if count else {})}.items():
        say(slug, hive, f"{used} of hive {hive}", error)
    return count


def processes(redis: Any, hive: str) -> tuple[dict[str, Any] | None, bool]:
    """The processes ``hive`` reports, None when it reports none, and whether its report can be read. The hive of one
    that cannot counts as full, and one line names it."""
    from scripts.hive import registry

    try:
        raw: str | None = redis.get(f"{registry.key(hive)}:sessions")
    except BROKEN as exc:
        return _unreadable(hive, exc)
    return parsed(hive, raw)


def parsed(hive: str, raw: str | None) -> tuple[dict[str, Any] | None, bool]:
    """What ``processes`` answers, for a report already read."""
    try:
        report = None if raw is None else _checked(json.loads(raw))
    except BROKEN as exc:
        return _unreadable(hive, exc)
    _SAID.pop(f"hive {hive}", None)
    return report, True


def _unreadable(hive: str, exc: Exception) -> tuple[None, bool]:
    if isinstance(exc, WHOLE_STORE):
        raise exc
    error = f"{type(exc).__name__}: {exc}"
    _once(f"hive {hive}", "", f"agents: hive {hive} process report unreadable, counted as full: {error}")
    return None, False


def _checked(report: Any) -> dict[str, Any]:
    """The report itself, when it holds a number for each slot and lists of executions."""
    if not isinstance(report, dict):
        raise TypeError("the report is no object")
    slots = cast(dict[str, Any], report)
    if any(type(count) is not int for slot, count in slots.items() if slot != "_executions"):
        raise TypeError("the count of a slot is no number")
    executions: object = slots.get("_executions", {})
    if not isinstance(executions, dict):
        raise TypeError("the executions are no object")
    for ids in cast(dict[str, object], executions).values():
        if not isinstance(ids, list) or not all(isinstance(each, str) for each in cast(list[object], ids)):
            raise TypeError("the executions of a slot are no list of names")
    return slots


def on_logins(store: RedisStore, found: Listed) -> set[str]:
    """The executions of the listed workers on a claude ai login. One whose settings cannot be read is none."""
    executions: set[str] = set()
    for slug, agents in found.rows.items():
        try:
            executions |= {agent.execution_id for agent in agents if seat_classes.class_on_login(store, slug, agent)}
        except BROKEN as exc:
            if isinstance(exc, WHOLE_STORE):
                raise
    return executions


def seats_apart(report: dict[str, Any], slot: str, seated: set[str], classed: set[str]) -> int:
    """The processes of ``slot`` that belong to masters and slaves: those reported on a login, without the ones of
    ``classed`` workers, and never fewer than the ``seated`` executions."""
    ran = set(report.get("_executions", {}).get(slot, []))
    return max(report.get(f"interactive:{slot}", 0) - len(ran & classed), len(ran & seated))


def _unclaimed(report: dict[str, Any], agents: list[AgentRecord], classed: set[str]) -> int:
    """The processes of a hive's sessions report that belong to no listed agent and to no interactive session."""
    executions: dict[str, list[str]] = report.get("_executions", {})
    seated = {agent.execution_id for agent in agents if agent.lane in (MASTER, SLAVE)}
    workers = {agent.execution_id for agent in agents} - seated
    count = 0
    for slot, processes in report.items():
        if slot == "_executions" or slot.startswith("interactive:"):
            continue
        ran = set(executions.get(slot, []))
        count += max(0, processes - seats_apart(report, slot, seated, classed) - len(ran & workers))
    return count


def say(slug: str, where: str, used: str, error: str) -> None:
    """One line that names the swarm and the number used, again only once that text changes for ``where``."""
    _once(slug, where, f"agents: swarm={slug} unreadable, counted with {used}: {error}")


def _once(about: str, where: str, line: str) -> None:
    said = _SAID.setdefault(about, {})
    if said.get(where) != line:
        said[where] = line
        print(line, file=sys.stderr, flush=True)
