import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from hooks.context import quota_refresh
from scripts.inbox.store import InboxStore
from scripts.routing.slots import account_key
from scripts.swarm import capacity, quota_notice
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm_v2 import front_door


@dataclass(frozen=True)
class Thresholds:
    week: float = 90

    @classmethod
    def from_env(cls, environ: dict) -> "Thresholds":
        thresholds = cls(float(environ.get("AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT", "90")))
        if not 0 < thresholds.week < float(environ.get("AGENTIHOOKS_HANDOFF_WEEK_PCT", "98")):
            raise ValueError("quota warning thresholds must be positive and below the hard handoff thresholds")
        return thresholds


def master_thresholds(thresholds: Thresholds) -> Thresholds:
    """The front door master's warning, only at its master floor: one hundred minus the primary login reserve of the
    week, as the hive master selection reads it."""
    from scripts.routing import reservation

    return replace(thresholds, week=100 - reservation.primary_reserve_pct(os.environ))


def judged(
    slug: str, agent: AgentRecord, account: capacity.Account, thresholds: Thresholds
) -> tuple[capacity.Account, Thresholds]:
    """The account and the thresholds a running agent is warned by. The hold of an account for a live master warns
    workers only. An agent of another lane on a claude ai login is warned at the line that login closes to its
    successor, so the next one never starts on the login its predecessor was told to leave."""
    from scripts.routing import reservation

    if agent.lane == MASTER:
        limits = master_thresholds(thresholds) if front_door.holds(slug, agent.seat) else thresholds
        return replace(account, reserved=""), limits
    if agent.lane == SLAVE or agent.route_kind not in front_door.LOGIN_ROUTES:
        return account, thresholds
    primary = account_key(account.name) == account_key(reservation.primary_login())
    line = 100 - reservation.master_week_floor(os.environ) if primary else reservation.master_leaves()
    return replace(account, reserved=""), replace(thresholds, week=line)


def windows(account: capacity.Account, thresholds: Thresholds) -> list[str]:
    if account.kind == "api" or account.state == "UNKNOWN":
        return []
    left = account.week_left
    return ["week"] if left is not None and (100 - left >= thresholds.week or account.reserved != "") else []


def observed(account: capacity.Account) -> list[str]:
    """The week window when ``account`` actually reports it, whether or not it is currently crossed."""
    if account.kind == "api" or account.state == "UNKNOWN" or account.week_left is None:
        return []
    return ["week"]


def trigger(account: capacity.Account, thresholds: Thresholds) -> str:
    return next(iter(windows(account, thresholds)), "")


def _window_text(account: capacity.Account, window: str) -> str:
    from hooks.context.quota_policy import reset_when

    left = account.week_left
    reset = account.week_resets_at
    when = f"it resets {reset_when(reset)}" if reset else "its reset time is unknown"
    return f"has used {100 - left:g}% of its {window} window, {left:g}% left; {when}"


def levels(account: capacity.Account, thresholds: Thresholds, crossed: list[str]) -> dict[str, tuple[float, float]]:
    """The percent used and the level behind a warning on the week; a reserved account crosses at the worker line."""
    from scripts.routing import reservation

    if "week" not in crossed or account.week_left is None:
        return {}
    used = 100 - account.week_left
    return {"seven_day": (used, thresholds.week if used >= thresholds.week else 100 - reservation.WORKER_WEEK_LEFT)}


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
    fields = [f"{agent.name}:week" for agent in agents]
    periods = quota_notice.marks(store, periods_key, fields)
    for agent in agents:
        account = accounts.get((agent.harness, agent.account))
        if agent.state == "finished" or account is None:
            continue
        account, limits = judged(slug, agent, account, thresholds)
        life, due = str(agent.started_at), []
        crossed_now = windows(account, limits)
        waiting = account.unanswered and account.harness in unsure
        sure = windows(replace(account, reserved=""), limits) if waiting else crossed_now
        known_windows = observed(account)
        for window in sure:
            field, period = f"{agent.name}:{window}", f"{life}:{account.week_resets_at}"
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
    if account.state == "UNKNOWN" or account.week_left is None:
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
                key=lambda row: (-100 if row.kind == "api" else -row.week_left, row.name),
            )
    return None
