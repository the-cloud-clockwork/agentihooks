from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from hooks.context import quota_refresh
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import capacity
from scripts.tick import pool

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm.tick import Ledger, Runtime

HURRY = "Your account has fifteen percent or less quota left. Finish the current step and push."
HANDOFF_OPENING = "Your account is at the quota handoff threshold."
WARNING_OPENING = "QUOTA HANDOFF WARNING:"
STALE_S = 180
LEFT: dict[str, dict[str, float]] = {
    "handoff": {"five_hour": 5, "seven_day": 2},
    "hurry": {"five_hour": 15, "seven_day": 15},
}
REFRESHED = "the quota of its account was refreshed"
HANDOFF = HANDOFF_OPENING + (
    " Commit, push, write the Handoff v2 document, "
    "then run agentihooks swarm {slug} handoff <doc> --reason quota and stop. "
    "A successor on another account will take your seat."
)


def crossings(account: dict[str, Any], kind: str) -> dict[str, tuple[float, float]]:
    """The windows at or past the line of ``kind``: the percent used and that line."""
    left = {
        "five_hour": None if account["harness"] == "codex" else account["five_left"],
        "seven_day": account["week_left"],
    }
    lines = LEFT[kind]
    return {
        name: (100 - now, 100 - lines[name]) for name, now in left.items() if now is not None and now <= lines[name]
    }


def level(account: dict[str, Any]) -> str:
    return next((kind for kind in LEFT if crossings(account, kind)), "")


def is_notice(item: Item) -> bool:
    return item.sender == "swarm" and (item.text == HURRY or item.text.startswith((HANDOFF_OPENING, WARNING_OPENING)))


def known(row: dict) -> bool:
    """Whether ``row`` carries an actual reading: not unknown, and at least one of its windows is not None."""
    five = None if row["harness"] == "codex" else row["five_left"]
    return row["state"] != "UNKNOWN" and (five is not None or row["week_left"] is not None)


def marks(store: RedisStore, key: str, fields: list[str]) -> dict[str, str]:
    """The stored marks of ``fields`` alone, read in one request, so the pass never reads rows of agents long gone."""
    found: list[str | None] = store.redis.hmget(key, fields) if fields else []
    return {field: mark for field, mark in zip(fields, found, strict=True) if mark is not None}


def withdraw(inbox: InboxStore, name: str, openings: tuple[str, ...]) -> bool:
    """Cancel the open quota messages of ``name`` that start with one of ``openings``.

    False while one is only just delivered: its session still has to confirm it, which puts it on record there."""
    done = True
    for world in inbox.worlds():
        for item in world.open_mail(name):
            if item.sender != "swarm" or not item.text.startswith(openings):
                continue
            if item.state == "pending":
                done = world.withdraw(item.id, "swarm", REFRESHED, expected_receiver=None) is not None and done
            elif item.state == "delivered":
                done = False
            else:
                world.settle(item.id, "swarm", "cancel", REFRESHED)
    return done


def apply(slug: str, store: RedisStore, decision: dict[str, Any]) -> list[str]:
    """Send each working lane agent the quota notice its account level calls for, fanned out over the pass workers."""
    accounts = {(row["harness"], row["name"]): row for row in decision.get("accounts", [])}
    key = store.key(slug, "quota-notices")
    agents = [agent for agent in store.agents(slug) if agent.lane in capacity.LANES and agent.state == "working"]
    notices = marks(store, key, [f"{agent.name}:{agent.started_at}" for agent in agents])
    warning_lives = marks(store, store.key(slug, "quota-warning-lives"), [agent.name for agent in agents])
    inbox = InboxStore(store.redis)

    def one(agent: Any) -> list[str]:
        """Return the notice action sent to ``agent``, if any."""
        row = accounts.get((agent.harness, agent.account))
        if row is None or row["state"] == "UNKNOWN":
            return []
        kind = level(row)
        life = f"{agent.name}:{agent.started_at}"
        previous = notices.get(life)
        if not kind:
            if previous is not None and known(row) and withdraw(inbox, agent.name, (HURRY, HANDOFF_OPENING)):
                store.redis.hdel(key, life)
            return []
        if previous == "handoff" and kind == "hurry" and withdraw(inbox, agent.name, (HANDOFF_OPENING,)):
            store.redis.hset(key, life, kind)
        if previous in (kind, "handoff") or warning_lives.get(agent.name) == str(agent.started_at):
            return []
        text = HANDOFF.format(slug=slug) if kind == "handoff" else HURRY
        inbox.send("swarm", agent.name, text, ref=quota_refresh.order_ref(crossings(row, kind)))
        store.redis.hset(key, life, kind)
        return [f"sent {agent.name} the quota {kind}"]

    return [action for found in pool.fan_out(one, agents) for action in found]


def notices(slug: str, store: RedisStore, now_ms: int) -> list[str]:
    from scripts.swarm import quota_handoff

    decision: dict[str, Any] = capacity.read(store, slug)
    return quota_handoff.warn(slug, store, dict(os.environ)) + apply(slug, store, decision) + stale(decision, now_ms)


def refresh(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: Ledger,
    runtime: Runtime,
    now_ms: int,
    deadline: Any = None,
) -> list[str]:
    if deadline is not None:
        from scripts.tick import quota_path

        return quota_path.refresh(slug, config, store, ledger, runtime, now_ms, deadline)
    return capacity.apply(slug, config, store, ledger, runtime, now_ms) + notices(slug, store, now_ms)


def stale(decision: dict[str, Any], now_ms: int) -> list[str]:
    """Name the newest quota reading's age once it passes ``STALE_S``, which means the quota prober stopped."""
    rows: list[dict[str, Any]] = decision.get("accounts", [])
    seen = [float(row["observed_at"]) for row in rows if row.get("observed_at") is not None]
    if not seen:
        return []
    age = int(now_ms / 1000 - max(seen))
    return [f"quota readings are {age} seconds old; the quota prober has not refreshed them"] if age > STALE_S else []
