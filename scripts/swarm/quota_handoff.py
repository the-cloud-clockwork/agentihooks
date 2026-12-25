import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from hooks.context import quota_refresh
from scripts.inbox.store import InboxStore
from scripts.swarm import capacity, quota_notice
from scripts.swarm.store import MASTER, RedisStore
from scripts.swarm_v2 import front_door


@dataclass(frozen=True)
class Thresholds:
    week: float = 90
    five: float = 95

    @classmethod
    def from_env(cls, environ: dict) -> "Thresholds":
        thresholds = cls(
            float(environ.get("AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT", "90")),
            float(environ.get("AGENTIHOOKS_HANDOFF_WARN_5H_PCT", "95")),
        )
        hard_week = float(environ.get("AGENTIHOOKS_HANDOFF_WEEK_PCT", "98"))
        hard_five = float(environ.get("AGENTIHOOKS_HANDOFF_5H_PCT", "99"))
        if not (0 < thresholds.week < hard_week and 0 < thresholds.five < hard_five):
            raise ValueError("quota warning thresholds must be positive and below the hard handoff thresholds")
        return thresholds


def master_thresholds(thresholds: Thresholds) -> Thresholds:
    """The front door master's warnings, only at its master floor: one hundred minus the primary login reserve of the
    week and one hundred minus the hard five hour handoff, as the hive master selection reads them."""
    from scripts.routing import reservation

    return replace(
        thresholds, week=100 - reservation.primary_reserve_pct(os.environ), five=100 - reservation.master_five_floor()
    )


def windows(account: capacity.Account, thresholds: Thresholds) -> list[str]:
    if account.kind == "api" or account.state == "UNKNOWN":
        return []
    return [
        window
        for window, left, limit in (
            ("week", account.week_left, thresholds.week),
            ("five hour", account.five_left, thresholds.five),
        )
        if (account.harness != "codex" or window == "week")
        and left is not None
        and (100 - left >= limit or (window == "week" and account.reserved != ""))
    ]


def observed(account: capacity.Account) -> list[str]:
    """The windows ``account`` actually reports, whether or not any of them is currently crossed."""
    if account.kind == "api" or account.state == "UNKNOWN":
        return []
    return [
        window
        for window, left in (("week", account.week_left), ("five hour", account.five_left))
        if (account.harness != "codex" or window == "week") and left is not None
    ]


def trigger(account: capacity.Account, thresholds: Thresholds) -> str:
    return next(iter(windows(account, thresholds)), "")


def _reset(account: capacity.Account, window: str) -> int | None:
    return account.week_resets_at if window == "week" else account.five_resets_at


def _window_text(account: capacity.Account, window: str) -> str:
    from hooks.context.quota_policy import reset_when

    left = account.week_left if window == "week" else account.five_left
    reset = _reset(account, window)
    when = f"it resets {reset_when(reset)}" if reset else "its reset time is unknown"
    return f"has used {100 - left:g}% of its {window} window, {left:g}% left; {when}"


def levels(account: capacity.Account, thresholds: Thresholds, crossed: list[str]) -> dict[str, tuple[float, float]]:
    """Per crossed window the percent used and the level behind the warning; a reserved account crosses at the worker
    line of its week."""
    from scripts.routing import reservation

    found = dict[str, tuple[float, float]]()
    for window, name, left, level in (
        ("week", "seven_day", account.week_left, thresholds.week),
        ("five hour", "five_hour", account.five_left, thresholds.five),
    ):
        if window in crossed and left is not None:
            found[name] = (100 - left, level if 100 - left >= level else 100 - reservation.WORKER_WEEK_LEFT)
    return found


def directive(slug: str, account: capacity.Account, crossed: list[str]) -> str:
    return (
        f"{quota_notice.WARNING_OPENING} {account.harness} account {account.name} "
        f"{'. It '.join(_window_text(account, window) for window in crossed)}. "
        "Finish your current step and write your Handoff v2 with the handoff skill while quota remains. "
        f"Submit it with agentihooks swarm {slug} handoff DOC --reason quota, then stop. "
        "The tick keeps your seat and task and routes the successor to an account with room. "
        "This warning does not block tools or terminate your running agent."
    )


def unsettled(slug: str, store: RedisStore, accounts: Iterable[capacity.Account], now_ms: int) -> set[str]:
    """The harnesses whose look up of the live masters fails for under two minutes since its last answer, so an account
    it holds is no reason yet to warn a worker."""
    from hooks.context.quota_policy import SILENT_S

    key = store.key(slug, "quota-silence")
    failing = {account.harness for account in accounts if account.unanswered}
    since = quota_notice.marks(store, key, sorted(capacity.LABELS))
    for harness in since.keys() - failing:
        store.redis.hdel(key, harness)
    for harness in failing - since.keys():
        store.redis.hset(key, harness, str(now_ms))
    return {harness for harness in failing if 0 <= now_ms - int(since.get(harness, now_ms)) < SILENT_S * 1000}


def warn(slug: str, store: RedisStore, environ: dict, now_ms: int | None = None) -> list[str]:
    thresholds = Thresholds.from_env(environ)
    accounts = {
        (row["harness"], row["name"]): capacity.Account(**row) for row in capacity.read(store, slug).get("accounts", [])
    }
    unsure = unsettled(slug, store, accounts.values(), int(time.time() * 1000) if now_ms is None else now_ms)
    key, actions = store.key(slug, "quota-warnings"), []
    lives_key, periods_key = store.key(slug, "quota-warning-lives"), store.key(slug, "quota-warning-periods")
    agents, inbox = store.agents(slug), InboxStore(store.redis)
    lives = quota_notice.marks(store, lives_key, [agent.name for agent in agents])
    fields = [f"{agent.name}:{window}" for agent in agents for window in ("week", "five hour")]
    periods = quota_notice.marks(store, periods_key, fields)
    for agent in agents:
        account = accounts.get((agent.harness, agent.account))
        if agent.state == "finished" or account is None:
            continue
        account = replace(account, reserved="") if agent.lane == MASTER else account
        front = agent.lane == MASTER and front_door.holds(slug, agent.seat)
        life, due = str(agent.started_at), []
        limits = master_thresholds(thresholds) if front else thresholds
        crossed_now = windows(account, limits)
        waiting = account.unanswered and account.harness in unsure
        sure = windows(replace(account, reserved=""), limits) if waiting else crossed_now
        known_windows = observed(account)
        for window in sure:
            field, period = f"{agent.name}:{window}", f"{life}:{_reset(account, window)}"
            if periods.get(field) != period:
                due.append((window, field, period))
        for window in known_windows:
            if window in crossed_now:
                continue
            field = f"{agent.name}:{window}"
            if field in periods:
                store.redis.hdel(periods_key, field)
        if (
            not crossed_now
            and known_windows
            and lives.get(agent.name) == life
            and quota_notice.withdraw(inbox, agent.name, (quota_notice.WARNING_OPENING,))
        ):
            store.redis.hdel(lives_key, agent.name)
            store.redis.hdel(key, agent.name)
        if not due:
            continue
        crossed = [window for window, _, _ in due]
        text, about = directive(slug, account, crossed), levels(account, limits, crossed)
        item = inbox.send("swarm", agent.name, text, ref=quota_refresh.order_ref(about))
        if lives.get(agent.name) != life:
            store.redis.hset(key, agent.name, item.id)
        store.redis.hset(lives_key, agent.name, life)
        store.redis.hset(periods_key, mapping={field: period for _, field, period in due})
        actions.append(f"early quota handoff warning sent to {agent.name}")
    return actions


def exclusion(account: capacity.Account, thresholds: Thresholds, predecessor: tuple | None = None) -> str:
    if (account.harness, account.name) == predecessor:
        return "is the account handing off"
    if not capacity.free_seats(account):
        return "has no free seats"
    if account.kind == "api":
        return ""
    if account.state == "UNKNOWN" or (
        account.week_left is None and (account.harness == "codex" or account.five_left is None)
    ):
        return "has no quota reading"
    if window := trigger(account, thresholds):
        return capacity.warning(window)
    return ""


def refusal(
    predecessor: tuple,
    harnesses: tuple,
    accounts: list[capacity.Account],
    reason: Callable[[capacity.Account], str],
    master: bool = False,
) -> str:
    reasons = "; ".join(f"{row.harness} {row.name} {reason(row)}" for row in accounts)
    message = (
        f"no {' or '.join(harnesses)} account can take the quota handoff from {predecessor[0]} account "
        f"{predecessor[1]}: {reasons or 'no accounts were observed'}"
    )
    if master:
        message += "; ask through the inbox for a master login slot added with agentihooks claude login --master"
    return message


def successor(
    accounts: list[capacity.Account], harnesses: tuple[str, ...], thresholds: Thresholds
) -> capacity.Account | None:
    for harness in harnesses:
        eligible = [row for row in accounts if row.harness == harness and not exclusion(row, thresholds)]
        if eligible:
            return min(
                eligible,
                key=lambda row: (
                    -100
                    if row.kind == "api"
                    else -row.week_left
                    if row.harness == "codex"
                    else -min(value for value in (row.five_left, row.week_left) if value is not None),
                    row.name,
                ),
            )
    return None
