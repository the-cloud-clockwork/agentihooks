"""The agents of every swarm for a count that must not stop on one broken swarm. A list that cannot be read answers with
the last good one this process read; a swarm with none is named unread, and its reader counts the processes of the hive
in its place. A store that is down still raises, because an outage never reads as no agents."""

import json
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from scripts.storage.errors import BadValue, LoginMalformed, StoreRefused
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, SwarmError, Unreachable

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
    at all, ``full`` for a swarm with no list and nothing beside a kept one."""
    from scripts.hive import registry

    if not found.unread and not found.kept:
        return 0
    raw: str | None = redis.get(f"{registry.key(hive)}:sessions")
    if raw is None:
        count, used = full if found.unread else 0, f"all {full} places"
    else:
        count = _unclaimed(json.loads(raw), found.agents)
        used = f"the {count} processes beside the listed agents"
    for slug, error in {**found.unread, **(found.kept if count else {})}.items():
        say(slug, hive, f"{used} of hive {hive}", error)
    return count


def _unclaimed(report: dict[str, Any], agents: list[AgentRecord]) -> int:
    """The processes of a hive's sessions report that belong to no listed agent and to no interactive session."""
    executions: dict[str, list[str]] = report.get("_executions", {})
    seated = {agent.execution_id for agent in agents if agent.lane in (MASTER, SLAVE)}
    workers = {agent.execution_id for agent in agents} - seated
    count = 0
    for slot, processes in report.items():
        if slot == "_executions" or slot.startswith("interactive:"):
            continue
        ran = set(executions.get(slot, []))
        apart = max(report.get(f"interactive:{slot}", 0), len(ran & seated))
        count += max(0, processes - apart - len(ran & workers))
    return count


def say(slug: str, where: str, used: str, error: str) -> None:
    """One line that names the swarm and the number used, again only once that text changes for ``where``."""
    line = f"agents: swarm={slug} unreadable, counted with {used}: {error}"
    said = _SAID.setdefault(slug, {})
    if said.get(where) != line:
        said[where] = line
        print(line, file=sys.stderr, flush=True)
