"""The stored claude ai login a Claude slave shares with its master."""

import time
from typing import Any

from scripts import master_claude_login
from scripts.hive import placement
from scripts.inbox.seats import seat_address
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm.tick import SpawnError


def shares(lane: str, harness: str) -> bool:
    return lane == SLAVE and harness == "claude"


def slot(account: str) -> int:
    """The slot that stores the login of ``account`` while a master may still run on it, else 0."""
    key = placement.account_key(account)
    found = next(
        (row for row in master_claude_login.logins().items() if key and placement.account_key(row[1]) == key), None
    )
    return found[0] if found and not master_claude_login.drained(found[1], time.time()) else 0


def blocker(account: str) -> str:
    return "" if slot(account) else placement.slave_wait(account)


def route(lane: str, harness: str, saved: dict[str, Any] | None) -> list[str]:
    """The launch flags of a Claude slave, or a refusal that makes it wait; nothing for any other lane or harness."""
    if not shares(lane, harness):
        return []
    account = (saved or {}).get("account", "")
    number = slot(account)
    if not number:
        raise SpawnError(placement.slave_wait(account), "unavailable")
    return ["--route", "claude-ai", "--slot", str(number)]


def master_account(store: RedisStore, slug: str, seat: str) -> str:
    """The account the live master of a slave seat runs on, empty while none works."""
    from scripts.swarm_v2.slave_seats import master_of_slave

    paired = seat_address(slug, master_of_slave(seat.partition("@")[0]))
    records: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    return next((row.account for row in records if (row.lane, row.seat, row.state) == (MASTER, paired, "working")), "")


def apart(store: RedisStore, slug: str, agent: AgentRecord) -> str:
    """Why a dead Claude slave may not reopen: its master runs on another account now."""
    held = master_account(store, slug, agent.seat) if shares(agent.lane, agent.harness) else ""
    if not held or placement.account_key(held) == placement.account_key(agent.account):
        return ""
    return f"its master runs on {held}, not on {agent.account}"


def violations(store: RedisStore) -> list[str]:
    """Every working Claude slave off the login of its live master."""
    found = list[str]()
    slugs: list[str] = store.slugs()  # pyright: ignore[reportUnknownMemberType]
    for slug in slugs:
        records: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
        for agent in records:
            if agent.state != "working" or not shares(agent.lane, agent.harness):
                continue
            if agent.route_kind not in placement.LOGIN_ROUTES:
                found.append(f"{slug} slave {agent.name} runs on the token route {agent.route_kind or 'unknown'}")
            elif why := apart(store, slug, agent):
                found.append(f"{slug} slave {agent.name}: {why}")
    return found


def main() -> int:
    from scripts.swarm.store import connect

    found = violations(connect())
    print("\n".join(found) or "every Claude slave runs on the login of its master")
    return int(bool(found))


if __name__ == "__main__":
    raise SystemExit(main())
