"""The places of one swarm lane: its live agents on every hive against its cap, and the places agents left to a task."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from scripts.swarm import capacity, hash_pages, preempt
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord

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


def read(store: Any, slug: str, lane: str, agents: list[AgentRecord], now_ms: int, task: str = "") -> Places:
    """The lane's places; an agent that still runs ``task`` is its predecessor and holds none against it."""
    cap = _cap(store, slug, lane)
    running = [agent for agent in agents if agent.state not in TERMINAL_STATES]
    live = sum(agent.lane == lane and not (task and agent.task == task) for agent in running)
    if not cap or getattr(store, "redis", None) is None:
        return Places(lane, live, cap)
    ended = [agent for agent in agents if agent.state in TERMINAL_STATES]
    left = _asked(store, slug, lane, running, now_ms) | _handed(store, slug, lane, ended, now_ms)
    return Places(lane, live, cap, left - {agent.task for agent in running})


def _cap(store: Any, slug: str, lane: str) -> int | None:
    """The lane's cap as ``preempt.run`` reads it. An offer asks for it, so the plan lane has open plan work."""
    decision = capacity.read(store, slug) if getattr(store, "redis", None) is not None else {}
    return capacity.caps(decision, store.config(slug), {"plan": int(lane == "plan")}).get(lane)


def _asked(store: Any, slug: str, lane: str, running: Iterable[AgentRecord], now_ms: int) -> frozenset[str]:
    """The urgent or focused tasks an agent of the lane was asked to make room for and no longer runs."""
    waiting = {task for task, held in preempt.reservations(store, slug, now_ms).items() if held == lane}
    if not waiting:
        return frozenset()
    names = [agent.name for agent in running]
    return frozenset(waiting - set(hash_pages.picked(store.redis, store.key(slug, preempt.VICTIMS), names).values()))


def _handed(store: Any, slug: str, lane: str, ended: Iterable[AgentRecord], now_ms: int) -> frozenset[str]:
    """The tasks the lane's last agents handed off to a successor, without those handed off for urgent work."""
    rows = [json.loads(row) for row in store.redis.lrange(store.key(slug, HISTORY), -ENDED_ROWS, -1)]
    recent = [row for row in rows if now_ms - (row.get("ended_at") or 0) < KEPT_MS]
    last = {row["task"]: row["name"] for row in recent if row["lane"] == lane}
    last |= {agent.task: agent.name for agent in ended if agent.lane == lane}
    tasks = sorted(filter(None, last))
    if not tasks:
        return frozenset()
    envelopes = store.handoff_envelopes(slug, tasks)
    left = [task for task in tasks if _continues(envelopes[task], last[task], now_ms)]
    return frozenset(left) - preempt.gave_way(store, slug, left, now_ms)


def _continues(envelope: dict[str, Any] | None, name: str, now_ms: int) -> bool:
    if not envelope or envelope.get("agent") != name or envelope.get("reason") == STOPPED:
        return False
    return now_ms - datetime.fromisoformat(envelope["time"]).timestamp() * 1000 < KEPT_MS
