"""The places of one swarm lane: its live agents on every hive against its cap, and the places agents left to a task.

While ``HOLDS`` is off the hub only logs the offers a full lane would hold, and no hive counts its lanes."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from scripts.swarm import capacity, hash_pages, preempt
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord

HOLDS = True
DECISION = "quota-capacity"
HISTORY = "history"
ENDED_ROWS = 100  # pragma: no mutate
KEPT_MS = preempt.ANSWER_MS
STOPPED = "exit"


@dataclass(frozen=True)
class Places:
    """``live`` agents against ``cap``, None for a lane with no cap; ``left`` names the tasks a place was left to."""

    lane: str
    live: int
    cap: int | None
    left: frozenset[str] = frozenset()

    def refusal(self, task: str = "") -> str:
        """Why the lane starts no agent for the task, or for a task no place was left to when none is named. A left
        place counts as taken for every other task, and its own task takes it whatever the count is."""
        if self.cap is None or task in self.left or self.live + len(self.left) < self.cap:
            return ""
        kept = f" with {len(self.left)} kept for handed off or urgent work" if self.left else ""
        return f"{self.live} of {self.cap} {self.lane} agents{kept}"


def history(store: Any, slug: str) -> list[dict[str, Any]]:
    """The swarm's last ENDED_ROWS history rows."""
    return [json.loads(row) for row in store.redis.lrange(store.key(slug, HISTORY), -ENDED_ROWS, -1)]


def read(
    store: Any,
    slug: str,
    lane: str,
    agents: list[AgentRecord],
    now_ms: int,
    task: str = "",
    rows: Callable[[], list[dict[str, Any]]] | None = None,
) -> Places:
    """The lane's places; an agent that still runs ``task`` is its predecessor and holds none against it. ``rows`` gives
    the swarm's history to lanes that share it, read here without it."""
    cap = _cap(store, slug, lane)
    running = [agent for agent in agents if agent.state not in TERMINAL_STATES]
    live = sum(agent.lane == lane and not (task and agent.task == task) for agent in running)
    if not cap or getattr(store, "redis", None) is None:
        return Places(lane, live, cap)
    left = _Left(store, slug, lane, agents, now_ms, rows() if rows else history(store, slug))
    return Places(lane, live, cap, (left.asked() | left.handed()) - {agent.task for agent in running})


def _cap(store: Any, slug: str, lane: str) -> int | None:
    """The lane's cap as ``preempt.run`` reads it. An offer asks for it, so the plan lane has open plan work."""
    decision = capacity.read(store, slug) if getattr(store, "redis", None) is not None else {}
    return capacity.caps(decision, store.config(slug), {"plan": int(lane == "plan")}).get(lane)


class _Left:
    """The tasks an agent of the lane left its place to, read with the agents that ended in the last KEPT_MS."""

    def __init__(
        self, store: Any, slug: str, lane: str, agents: list[AgentRecord], now_ms: int, rows: list[dict[str, Any]]
    ) -> None:
        self.store, self.slug, self.lane, self.agents, self.now_ms = store, slug, lane, agents, now_ms
        self.ended = [row for row in rows if now_ms - (row.get("ended_at") or 0) < KEPT_MS]

    def asked(self) -> frozenset[str]:
        """The urgent or focused tasks an agent handed off for and no longer runs. One whose own agent ended since it
        claimed the place, as when its launch was refused, keeps it no longer."""
        found = preempt.reservations(self.store, self.slug, self.now_ms)
        waiting = {task: at for task, (lane, at) in found.items() if lane == self.lane}
        if not waiting:
            return frozenset()
        names = [agent.name for agent in self.agents if agent.state not in TERMINAL_STATES]
        key = self.store.key(self.slug, preempt.VICTIMS)
        held = set(hash_pages.picked(self.store.redis, key, names).values())
        held |= {row["task"] for row in self.ended if row["ended_at"] >= waiting.get(row["task"], self.now_ms)}
        return frozenset(waiting.keys() - held)

    def handed(self) -> frozenset[str]:
        """The tasks whose last agent handed off to a successor, without those handed off for urgent work."""
        last: dict[str, str] = {row["task"]: row["name"] for row in self.ended if row["lane"] == self.lane}
        last |= {a.task: a.name for a in self.agents if a.lane == self.lane and a.state in TERMINAL_STATES}
        tasks = sorted(task for task in last if task)
        if not tasks:
            return frozenset()
        envelopes = self.store.handoff_envelopes(self.slug, tasks)
        left = [task for task in tasks if _continues(envelopes[task], last[task], self.now_ms)]
        return frozenset(left) - preempt.gave_way(self.store, self.slug, left, self.now_ms)


def _continues(envelope: dict[str, Any] | None, name: str, now_ms: int) -> bool:
    if not envelope or envelope.get("agent") != name or envelope.get("reason") == STOPPED:
        return False
    return now_ms - datetime.fromisoformat(envelope["time"]).timestamp() * 1000 < KEPT_MS
