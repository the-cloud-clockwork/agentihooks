"""The front door master: the bare master seat alone faces the operator, in page chat and on the claude ai login.

Every other agent reaches the operator only through the front door's inbox. No agent asks the operator first: page
chat takes only the front door's answer to an operator line, and questions, priorities and needs operator follow ups
from agents are refused.
"""

import re
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any, Protocol

from scripts.gates import log
from scripts.gates.base import LedgerGate, Who
from scripts.inbox.seats import SeatRegistry, seat_address
from scripts.swarm.store import MASTER, AgentRecord
from scripts.swarm_v2 import masters, stand_in

NAME = "front-door"
CHAT = "chat"
CHAT_WRITES = ("add", "edit", "delete")
NEEDS_OPERATOR = re.compile(r"^followups/[^/]+/needs_operator$")
LOGIN_ROUTES = ("master-login", "interactive")
CLAUDE_AI_LOGIN = "claude ai login"
API = "API"


def seat(slug: str) -> str:
    return seat_address(slug, MASTER)


def holds(slug: str, held: str) -> bool:
    """A master with no seat predates seats and holds the front door."""
    return held in ("", seat(slug))


def landed(agent: AgentRecord) -> str:
    """The claude ai login when a master runs on it, or nothing for any other route."""
    return CLAUDE_AI_LOGIN if agent.route_kind in LOGIN_ROUTES else ""


def master_route(slug: str, agent: AgentRecord, held: list[str]) -> str:
    """The route a working Claude master landed on when it holds the seat the tick lead rule names over the held master
    seats; empty for every other agent."""
    return landed(agent) if door(slug, agent, held) else ""


def door(slug: str, agent: AgentRecord, held: list[str]) -> bool:
    """Whether the agent is the working Claude master on the seat the tick lead rule names over the held master
    seats."""
    working = agent.lane == MASTER and agent.state == "working" and agent.harness == "claude"
    lead = masters.lead_of(slug, held)
    return working and lead in (agent.seat or seat(slug), agent.seat or agent.name)


def quota(slug: str, agent: AgentRecord, held: list[str]) -> str:
    """The quota the front door master runs on: its account when it landed on the claude ai login, the login itself
    when that launch recorded no account, API on any token or key; empty for every other agent."""
    if not door(slug, agent, held):
        return ""
    return (agent.account or CLAUDE_AI_LOGIN) if landed(agent) == CLAUDE_AI_LOGIN else API


def quotas(store: "Swarms") -> list[dict[str, str]]:
    """Every swarm's front door master quota by swarm name, read from the launch records the swarm store keeps."""
    found: list[dict[str, str]] = []
    for slug in sorted(store.slugs()):
        held = held_seats(store, slug)
        found += [
            {"swarm": slug, "quota": value} for agent in store.agents(slug) if (value := quota(slug, agent, held))
        ]
    return found


class Swarms(Protocol):
    """The swarm store reads that list every swarm's agents and the Redis its master seats live in."""

    redis: Any

    def slugs(self) -> list[str]: ...

    def agents(self, slug: str) -> list[AgentRecord]: ...


def master_routes(store: Swarms, live: Callable[[list[AgentRecord]], list[AgentRecord]]) -> dict[str, str]:
    """The route of every swarm's live front door master, keyed by the account it runs on; the seats are held over
    every record, as the tick holds them."""
    doors: list[tuple[AgentRecord, str]] = []
    for slug in store.slugs():
        held = held_seats(store, slug)
        doors += [(agent, found) for agent in store.agents(slug) if (found := master_route(slug, agent, held))]
    alive = {agent.name for agent in live([agent for agent, _ in doors])}
    return {agent.account: found for agent, found in doors if agent.name in alive}


def held_seats(store: Swarms, slug: str) -> list[str]:
    """The master seats the tick holds for a swarm, lead first, read over every agent record it keeps."""
    return list(masters.held(store.redis, slug, store.agents(slug)))  # pyright: ignore[reportUnknownMemberType]


def chat_write(op: dict) -> bool:
    return op.get("op") in CHAT_WRITES and op.get("thread") == CHAT and "by" in op


def shown(doc: dict[str, Any], op: dict[str, Any]) -> bool:
    """Whether the op adds a chat message the page already shows from the same writer, which changes nothing."""
    entries: list[dict[str, Any]] = doc.get(CHAT) or []
    return op["op"] == "add" and any(entry["id"] == op["id"] and entry.get("by") == op["by"] for entry in entries)


def asks_operator(op: dict) -> bool:
    kind = op.get("op")
    if kind == "priority":
        return True
    if kind == "add_item":
        return op.get("list") == "questions" or (op.get("list") == "followups" and bool(op.get("needs_operator")))
    return kind == "set" and op.get("value") is True and bool(NEEDS_OPERATOR.match(str(op.get("path"))))


def route(slug: str, acting: str = "") -> str:
    return f'send it to the front door master by inbox with agentihooks msg send {acting or seat(slug)} "<text>"'


def refusal(slug: str, held: str, acting: str = "") -> str:
    """Why held may not write page chat; acting is the seat a stand in record names as front door."""
    door = acting or seat(slug)
    return f"page chat belongs to the front door master {door}, so {held} cannot write it; {route(slug, door)}"


def say_refusal(slug: str, by: str) -> str:
    return (
        f"no agent writes to the operator first, so {by} cannot say to him; the front door answers him only when "
        f"he writes; {route(slug)}"
    )


def ask_refusal(slug: str, by: str) -> str:
    return (
        f"no agent asks the operator first, so {by} cannot add a question, priority or needs operator follow up; "
        f"the front door answers him only when he writes; {route(slug)}"
    )


def _connect():
    from scripts.swarm.store import redis_client

    return redis_client()


class Door:
    def __init__(
        self,
        slug: str,
        inner: LedgerGate | None = None,
        connect: Callable[[], Any] | None = None,
        home: Path | None = None,
    ) -> None:
        self.slug, self.inner, self.connect, self.home = slug, inner, connect or _connect, home
        self._redis = None

    def apply(self, doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply: Callable[..., Any]) -> bool:
        from scripts.swarm.naming import lane_of

        if "by" not in op:
            return self._inner(doc, op, ctx, apply)
        by = ctx.author(op["by"])
        lane = lane_of(by)
        if not lane:
            return self._inner(doc, op, ctx, apply)
        if asks_operator(op):
            return self._deny(by, ask_refusal(self.slug, by), ctx)
        if not chat_write(op):
            return self._inner(doc, op, ctx, apply)
        if lane != MASTER:
            return self._deny(by, refusal(self.slug, by), ctx)
        try:
            if self._redis is None:
                self._redis = self.connect()
            held = SeatRegistry(self._redis).known_seat(by)
            acting = stand_in.acting_seat(self._redis, self.slug)
            repeat = shown(doc, op) and bool(stand_in.history(self._redis, self.slug))
        except Exception as exc:  # a crashed door lets the write through, counted in the gate log
            reason = f"{type(exc).__name__}: {exc}"
            log.append(self.slug, log.Row.of(NAME, "fail-open", Who(name=by), "ledger", reason), self.home)
            return self._inner(doc, op, ctx, apply)
        if repeat or (held or seat(self.slug)) == acting:
            return self._inner(doc, op, ctx, apply)
        return self._deny(by, refusal(self.slug, held or by, acting), ctx)

    def _deny(self, by, reason, ctx):
        log.append(self.slug, log.Row.of(NAME, "deny", Who(name=by), "ledger", reason), self.home)
        ctx.refused.append(reason)
        return False

    def _inner(self, doc, op, ctx, apply):
        return self.inner.apply(doc, op, ctx, apply) if self.inner else apply(doc, op, ctx)

    def publish(self, rejected: Collection[str]) -> None:
        """Pass the committed write to the inner gate."""
        if self.inner:
            self.inner.publish(rejected)
