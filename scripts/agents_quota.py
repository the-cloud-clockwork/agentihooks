import argparse
import json
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from scripts import codex_router, quota_freshness, quota_state, session_bands
from scripts.claude_quota_balancer import (
    MASTERS_ONLY,
    OPEN,
    ProbeResult,
    QuotaWindow,
    _cap_text,
    _duration,
    _weight_text,
    account_cap,
)
from scripts.routing.slots import API, INTERACTIVE, SUBSCRIPTION, Slot, account_key

if TYPE_CHECKING:
    from scripts.codex_quota import CodexQuota
    from scripts.routing.master_account import MasterAccount
    from scripts.routing.reservation import Reservation
    from scripts.routing.slots import SlotSource

PAGE_TTL_S = 60
RETIRED_AFTER_S = session_bands.FRESH_SECONDS
STALE = "STALE"
CLOSED = "CLOSED"
DUPLICATE = "DUPLICATE"
DUPLICATE_SOURCE = "same ChatGPT account as {kept}; sign in its own account with agentihooks codex login {name}"
EXPIRED_SOURCE = "token expired: run {login}"
EXPIRED = "EXPIRED"
EXPIRING = "EXPIRING"
REFUSED = "REFUSED"
TOKEN_LOGIN = "agentihooks codex login {name}"
NEXT_MARK = "(next)"
RESERVED_MARK = "(reserved)"
CURRENT_MARK = "(current)"
MASTER_MARK = "MASTER"
NO_CURRENT = ""
CACHED = "cached"
FABLE_COLUMNS = ["FABLE LEFT", "FABLE RESET"]
MISSING = "-"
HARNESSES = ("claude", "codex")
UNLISTED = "+{count} sessions on unlisted account names"
COLUMNS = [
    "#",
    "HARNESS",
    "ACCOUNT",
    "KIND",
    "STATE",
    "SESSIONS",
    "WEIGHT",
    "CAP",
    "ROUTING LEFT",
    "5H LEFT",
    "5H RESET",
    "7D LEFT",
    "7D RESET",
    "AGE",
]
REFRESH_MIN_S = 60
_page_cache: dict[str, Any] = {}
_last_refresh: dict[str, float] = {}
_refresh_lock = threading.Lock()


@dataclass(frozen=True)
class QuotaRow:
    agent: str
    account: str
    state: str
    sessions: int
    five_hour_left: float | None
    seven_day_left: float | None
    seven_day_resets_at: int | None
    source: str
    five_hour_resets_at: int | None = None
    observed_at: float | None = None
    cap: int | None = None
    kind: str = SUBSCRIPTION
    weight: float | None = None
    master: str = ""
    selected: bool = False
    routing_left: float | None = None
    fable_left: float | None = None
    fable_resets_at: int | None = None
    identity: str = ""
    reserved: str = ""


def claude_rows(
    results: list[ProbeResult],
    sessions: dict[str, int],
    source: str = CACHED,
    observed: dict[str, float] | None = None,
    now: float | None = None,
    include_fable: bool = False,
) -> list[QuotaRow]:
    now = time.time() if now is None else now
    seen = observed or {}
    return [_claude_row(result, sessions, source, seen.get(result.account), now, include_fable) for result in results]


def _claude_row(
    result: ProbeResult, sessions: dict[str, int], source: str, seen: float | None, now: float, include_fable: bool
) -> QuotaRow:
    cap = account_cap(result, now, include_fable) if session_bands.fresh(seen, now) else None
    five = session_bands.left(result.five_hour.used, result.five_hour.resets_at, now)
    week = session_bands.left(result.seven_day.used, result.seven_day.resets_at, now)
    routing = quota_state.claude_left(five, week)
    row = QuotaRow(
        agent="claude",
        account=result.account,
        state=quota_state.shown(result.state, cap, routing),
        sessions=sessions.get(result.account, 0),
        five_hour_left=result.five_hour.remaining,
        seven_day_left=result.seven_day.remaining,
        seven_day_resets_at=result.seven_day.resets_at,
        source=source,
        five_hour_resets_at=result.five_hour.resets_at,
        observed_at=seen,
        cap=cap,
        routing_left=routing,
        fable_left=result.fable.remaining,
        fable_resets_at=result.fable.resets_at,
    )
    if seen is None or session_bands.fresh(seen, now):
        return row
    return replace(row, state=STALE, five_hour_left=None, seven_day_left=None, routing_left=None, fable_left=None)


def _codex_state(
    account: "codex_router.CodexAccount", quota: "CodexQuota | None", now: float, environ: Mapping[str, str] | None
) -> str:
    if not account.signed_in:
        return "SIGNED_OUT"
    if quota is None:
        return "UNKNOWN"
    if quota.expired:
        return quota.state
    if not codex_router.usable(quota, now, environ):
        return STALE
    current = quota if session_bands.fresh(quota.observed_at, now) else replace(quota, five_hour=QuotaWindow())
    return current.state_at(now)


def _codex_source(account: "codex_router.CodexAccount", quota: "CodexQuota | None", now: float) -> str:
    if quota is None:
        return "no session log"
    if quota.expired:
        return EXPIRED_SOURCE.format(
            login=f"agentihooks codex login {account.name}" if account.is_token else "codex login"
        )
    seen = f"session-log {_duration(int(now), int(quota.observed_at))} ago"
    return f"{seen}, {quota.reached}" if quota.reached else seen


def codex_rows(
    accounts: list["codex_router.CodexAccount"],
    quotas: "Mapping[str, CodexQuota | None]",
    sessions: dict[str, int],
    now: float,
    environ: Mapping[str, str] | None = None,
    identities: Mapping[str, str] | None = None,
) -> list[QuotaRow]:
    rows: list[QuotaRow] = []
    for account in accounts:
        quota = quotas.get(account.name)
        known = quota is not None and not quota.expired
        fresh = known and session_bands.fresh(cast("CodexQuota", quota).observed_at, now)
        measured = known and not codex_router.stale_reset(cast("CodexQuota", quota), now, environ)
        week = (
            session_bands.left(
                cast("CodexQuota", quota).seven_day.used, cast("CodexQuota", quota).seven_day.resets_at, now
            )
            if measured
            else None
        )
        cap = codex_router.account_cap(quota, now, environ) if account.signed_in and known else None
        rows.append(
            QuotaRow(
                agent="codex",
                account=account.name,
                state=quota_state.shown(_codex_state(account, quota, now, environ), cap, week),
                sessions=sessions.get(account.name, 0),
                five_hour_left=session_bands.left(
                    cast("CodexQuota", quota).five_hour.used, cast("CodexQuota", quota).five_hour.resets_at, now
                )
                if fresh
                else None,
                seven_day_left=week,
                seven_day_resets_at=quota.seven_day.resets_at if quota else None,
                source=_codex_source(account, quota, now),
                five_hour_resets_at=quota.five_hour.resets_at if quota else None,
                observed_at=quota.observed_at if quota else None,
                cap=cap,
                kind=account.kind,
                routing_left=week if account.signed_in else None,
                identity=(identities or {}).get(account.name, ""),
            )
        )
    return rows


def fingerprints(accounts: list["codex_router.CodexAccount"], environ: Mapping[str, str]) -> dict[str, str]:
    return {account.name: codex_router.fingerprint(codex_router.identity(account, environ)) for account in accounts}


def without_routing(rows: list[QuotaRow], accounts: list["codex_router.CodexAccount"]) -> list[QuotaRow]:
    """Accounts this environment holds no token for show their quota but take no routing share."""
    names = {account.name for account in accounts}
    return [replace(row, cap=None, routing_left=None) if row.account in names else row for row in rows]


def duplicate_rows(environ: Mapping[str, str], sessions: dict[str, int], now: float | None = None) -> list[QuotaRow]:
    """Token accounts the router refuses because another token account holds the same ChatGPT account or token."""
    tokens = codex_router.token_accounts(environ)
    repeated = codex_router.duplicates(tokens, environ, now)
    shadowed = codex_router.shadows(tokens, environ)
    repeated = {**repeated, **{name: repeated.get(kept, kept) for name, kept in shadowed.items()}}
    accounts = [codex_router.CodexAccount(name, f"{codex_router.CODEX_TOKEN_PREFIX}{name}") for name in repeated]
    identities = fingerprints(accounts, environ)
    return [
        QuotaRow(
            agent="codex",
            account=account.name,
            state=DUPLICATE,
            sessions=sessions.get(account.name, 0),
            five_hour_left=None,
            seven_day_left=None,
            seven_day_resets_at=None,
            source=DUPLICATE_SOURCE.format(kept=repeated[account.name], name=account.name),
            identity=identities[account.name],
        )
        for account in accounts
    ]


def _refused_state(account: "codex_router.CodexAccount", environ: Mapping[str, str], now: float) -> str:
    if not codex_router.expiring(account, environ, now):
        return REFUSED
    exp = codex_router.expires_at(account, environ)
    return EXPIRED if exp is not None and exp <= now else EXPIRING


def refused_rows(environ: Mapping[str, str], sessions: dict[str, int], now: float) -> list[QuotaRow]:
    """Token accounts the router refuses for their own credential, each naming what clears the refusal."""
    tokens = codex_router.token_accounts(environ)
    repeated = codex_router.duplicates(tokens, environ, now)
    rows: list[QuotaRow] = []
    for account in tokens:
        reason = codex_router.refusal(account, environ, now)
        if account.name in repeated or not reason:
            continue
        state = _refused_state(account, environ, now)
        rows.append(
            QuotaRow(
                agent="codex",
                account=account.name,
                state=state,
                sessions=sessions.get(account.name, 0),
                five_hour_left=None,
                seven_day_left=None,
                seven_day_resets_at=None,
                source=_refused_source(account, environ, state, reason),
            )
        )
    return rows


def _refused_source(account: "codex_router.CodexAccount", environ: Mapping[str, str], state: str, reason: str) -> str:
    login = TOKEN_LOGIN.format(name=account.name)
    if state == EXPIRED:
        return EXPIRED_SOURCE.format(login=login)
    if login in reason or environ[account.env_name].startswith(codex_router.API_KEY_PREFIX):
        return reason
    return f"{reason}; run {login}"


def with_unrouted(
    rows: list[QuotaRow], environ: Mapping[str, str], sessions: dict[str, int], now: float
) -> list[QuotaRow]:
    """Every token account the router refuses, duplicate or by credential, replacing any row the table lists for it."""
    found = {row.account: row for row in duplicate_rows(environ, sessions, now) + refused_rows(environ, sessions, now)}
    kept = [found.pop(row.account, row) if row.agent == "codex" else row for row in rows]
    return kept + list(found.values())


def next_account(
    pool: list["codex_router.CodexAccount"],
    quotas: "Mapping[str, CodexQuota | None]",
    sessions: dict[str, int],
    now: float,
    environ: dict[str, str],
) -> str:
    """The account open placement would give the next launch, among accounts whose credential is not refused."""
    usable = [account for account in pool if not codex_router.refusal(account, environ)]
    try:
        return codex_router.select(usable, quotas, sessions, now, environ=environ)[0].name
    except codex_router.RoutingError:
        return ""


def mark_next(rows: list[QuotaRow], account: str) -> list[QuotaRow]:
    return [replace(row, selected=True) if account and row.account == account else row for row in rows]


def render(rows: list[QuotaRow], now: int, unlisted: int = 0, fable: bool = False, current: str = NO_CURRENT) -> str:
    columns = [*COLUMNS, *(FABLE_COLUMNS if fable else [])]
    table: list[list[str]] = []
    rank = 0
    for row in _ordered(rows):
        rank += row.kind == SUBSCRIPTION
        cells = _cells(str(rank) if row.kind == SUBSCRIPTION else MISSING, row, now, current)
        fable_cells = [_left(row.fable_left), _reset(row.fable_left, row.fable_resets_at, now)]
        table.append([*cells, *(fable_cells if fable else [])])
    widths = [max(len(cell) for cell in column) for column in zip(columns, *table)]
    lines = [columns, ["-" * width for width in widths], *table]
    text = "\n".join("  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() for line in lines)
    return f"{text}\n{UNLISTED.format(count=unlisted)}" if unlisted > 0 else text


def _ordered(rows: list[QuotaRow]) -> list[QuotaRow]:
    def key(row: QuotaRow) -> tuple[int, bool, bool, float]:
        harness = HARNESSES.index(row.agent) if row.agent in HARNESSES else len(HARNESSES)
        return harness, row.kind != SUBSCRIPTION, row.routing_left is None, -(row.routing_left or 0)

    return sorted(rows, key=key)


def _left(value: float | None) -> str:
    return MISSING if value is None else f"{value:.0f}%"


def _reset(left: float | None, resets_at: int | None, now: int) -> str:
    return MISSING if left is None or resets_at is None or resets_at <= now else _duration(resets_at, now)


def _cells(rank: str, row: QuotaRow, now: int, current: str) -> list[str]:
    cap = MISSING if row.cap is None else _cap_text(row.cap)
    mark = CURRENT_MARK if current and row.agent == "claude" and row.account == current else ""
    return [
        rank,
        row.agent,
        " ".join(
            part
            for part in (
                row.account,
                row.identity and f"#{row.identity}",
                mark,
                row.master,
                RESERVED_MARK if row.reserved else "",
                NEXT_MARK if row.selected else "",
            )
            if part
        ),
        row.kind,
        row.state,
        f"{row.sessions}/{cap}",
        _weight_text(row.weight),
        cap,
        _left(row.routing_left),
        _left(row.five_hour_left),
        _reset(row.five_hour_left, row.five_hour_resets_at, now),
        _left(row.seven_day_left),
        _reset(row.seven_day_left, row.seven_day_resets_at, now),
        MISSING if row.observed_at is None else quota_freshness.age(row.observed_at, now),
    ]


def unlisted_sessions(rows: list[QuotaRow], sessions: Mapping[str, Mapping[str, int]]) -> int:
    listed = {(row.agent, row.account) for row in rows}
    return sum(
        count for harness, live in sessions.items() for name, count in live.items() if (harness, name) not in listed
    )


def api_row(slot: Slot) -> QuotaRow:
    return QuotaRow(
        agent=slot.harness,
        account=slot.account,
        state=OPEN,
        sessions=slot.sessions,
        five_hour_left=None,
        seven_day_left=None,
        seven_day_resets_at=None,
        source=slot.provider,
        cap=slot.cap,
        kind=API,
        weight=slot.weight,
    )


def api_rows(source: "SlotSource", harness: str, now: float) -> list[QuotaRow]:
    from scripts.routing import place

    slots, weight = place.api_side(source, harness, os.environ, now)
    return [api_row(replace(slot, weight=weight)) for slot in slots]


def _masters(harness: str = "") -> dict[str, "MasterAccount"]:
    from scripts.routing import master_account

    return {name: master for name, master in master_account.load(os.environ).items() if harness in ("", name)}


def _interactive_row(master: "MasterAccount", sessions: dict[str, int]) -> QuotaRow:
    return QuotaRow(
        agent=master.harness,
        account=master.slug,
        state=MASTERS_ONLY,
        sessions=sessions.get(master.slug, 0),
        five_hour_left=None,
        seven_day_left=None,
        seven_day_resets_at=None,
        source="interactive login",
        kind=INTERACTIVE,
        master=master.marker,
    )


def _mark(row: QuotaRow, master: "MasterAccount | None") -> QuotaRow:
    declared = master is not None and row.kind != API and row.account == master.slug
    return replace(row, master=cast("MasterAccount", master).marker) if declared else row


def with_masters(rows: list[QuotaRow], masters: dict[str, "MasterAccount"], sessions: dict[str, int]) -> list[QuotaRow]:
    marked = [_mark(row, masters.get(row.agent)) for row in rows]
    claude = masters.get("claude")
    if claude and claude.kind == INTERACTIVE and not any(row.master for row in marked if row.agent == "claude"):
        index = next((i for i, row in enumerate(marked) if row.agent != "claude"), len(marked))
        marked.insert(index, _interactive_row(claude, sessions))
    return marked


def with_master_routes(rows: list[QuotaRow], routes: Mapping[str, str]) -> list[QuotaRow]:
    """Mark each Claude row a live front door master runs on with the route it runs on."""
    keyed = {account_key(account): route for account, route in routes.items()}
    return [
        replace(row, master=f"{row.master or MASTER_MARK} ({route})")
        if row.agent == "claude" and (route := keyed.get(account_key(row.account)))
        else row
        for row in rows
    ]


def _master_routes() -> dict[str, str]:
    from redis.exceptions import RedisError

    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.status import live_agents
    from scripts.swarm.store import RedisStore, redis_client  # pyright: ignore[reportUnknownVariableType]
    from scripts.swarm_v2 import front_door

    try:
        runtime = HerdrRuntime()
        return front_door.master_routes(RedisStore(redis_client()), lambda agents: live_agents(agents, runtime))
    except (RedisError, OSError):
        return {}


def router_environ(environ: MutableMapping[str, str]) -> MutableMapping[str, str]:
    from scripts import operator_env

    operator_env.fill(environ)
    return environ


def _claude(refresh: bool, timeout: float) -> list[QuotaRow]:
    from hooks.context.account_sessions import sessions_by_account
    from scripts.claude_quota_balancer import cached_observations, collect_results, discover_credentials
    from scripts.install import _load_claude_runtime_env
    from scripts.routing.claude_api import ClaudeApiSource

    _load_claude_runtime_env()
    credentials = discover_credentials(router_environ(dict(os.environ)))
    sessions = sessions_by_account()
    if credentials:
        results, source = collect_results(
            credentials, refresh=refresh, timeout=timeout, claude_bin=shutil.which("claude") or "claude"
        )
    else:
        results, source = [], "cached"
    observed = {result.account: at for at, result in cached_observations()}
    rows = claude_rows(results, sessions, source, observed) + api_rows(ClaudeApiSource(sessions), "claude", time.time())
    return with_masters(rows, _masters("claude"), sessions)


def _codex(now: float, force: bool = False) -> list[QuotaRow]:
    from hooks.context.account_sessions import codex_sessions_by_account
    from scripts import codex_router
    from scripts.routing.codex_api import CodexApiSource

    environ = router_environ(dict(os.environ))
    pool = codex_router.CodexAccountSource().pool(environ)
    sessions = codex_sessions_by_account()
    live = codex_router.routed_live(pool, sessions, environ)
    quotas = cast("Callable[..., dict[str, CodexQuota | None]]", codex_router.fresh_quotas)(
        pool, environ, now, force=force
    )
    quotas.update(codex_router.quotas(live, environ))
    identities = fingerprints(pool + live, environ)
    rows = without_routing(codex_rows(pool + live, quotas, sessions, now, identities=identities), live)
    rows = with_unrouted(rows, os.environ, sessions, now)
    master = _masters("codex").get("codex")
    marked = [_mark(row, master) for row in rows + api_rows(CodexApiSource(sessions), "codex", now)]
    return mark_next(marked, next_account(pool, quotas, sessions, now, dict(environ)))


def _render_live(
    rows: list[QuotaRow], sessions: dict[str, int], now: float, fable: bool = False, current: str = NO_CURRENT
) -> str:
    from hooks.context.account_sessions import codex_sessions_by_account
    from scripts.routing import reservation

    live = {"claude": sessions, **({} if fable else {"codex": codex_sessions_by_account()})}
    table = render(rows, int(now), unlisted_sessions(rows, live), fable, current)
    environ = router_environ(dict(os.environ))
    notes = [] if fable else [*codex_router.identity_warnings(environ), codex_router.default_distinction(environ)]
    for harness in sorted({row.agent for row in rows if row.master}):
        held = reservation.current(harness, os.environ)
        if held and held.reason:
            notes.append(f"{harness} {held.slug}: {held.reason}")
    return "\n".join([table, *(note for note in notes if note)])


def tokenless_table(master: "MasterAccount | None", sessions: dict[str, int]) -> str:
    now = time.time()
    claude = [_interactive_row(master, sessions)] if master is not None and master.kind == INTERACTIVE else []
    return _render_live(claude + _codex(now), sessions, now)


def current_table(
    observations: list[tuple[float, ProbeResult]],
    probed: list[ProbeResult],
    names: set[str],
    sessions: dict[str, int],
    fable: bool,
    current: str,
) -> str:
    now = time.time()
    seen = {result.account: (at, result) for at, result in observations if result.account in names}
    seen.update({result.account: (now, result) for result in probed})
    observed = {account: at for account, (at, _) in seen.items()}
    results = [result for _, result in seen.values()]
    results += [_unprobed(name) for name in sorted(names - seen.keys())]
    return balance_table(results, sessions, now, fable, current, observed)


def _unprobed(account: str) -> ProbeResult:
    return ProbeResult(account, "", "UNKNOWN", None, QuotaWindow(), QuotaWindow())


def _observed(results: list[ProbeResult], now: float, fable: bool) -> dict[str, float]:
    from scripts.claude_quota_balancer import cached_observations

    cached = {result.account: at for at, result in cached_observations(include_fable=fable)}
    return {result.account: cached.get(result.account, now) for result in results}


def _week_left(row: QuotaRow, now: float) -> float | None:
    if row.seven_day_left is None:
        return None
    return session_bands.left(100 - row.seven_day_left, row.seven_day_resets_at, now)


def with_reservations(rows: list[QuotaRow], holds: Mapping[str, "Reservation | None"], now: float) -> list[QuotaRow]:
    return [
        replace(row, state=CLOSED, cap=0, reserved=held.reason)
        if (held := holds.get(row.agent)) and held.closes_row(row.agent, row.kind, row.account, _week_left(row, now))
        else row
        for row in rows
    ]


def balance_table(
    results: list[ProbeResult],
    sessions: dict[str, int],
    now: float,
    fable: bool = False,
    current: str = NO_CURRENT,
    observed: dict[str, float] | None = None,
) -> str:
    from scripts.routing import reservation
    from scripts.routing.claude_api import ClaudeApiSource

    observed = _observed(results, now, fable) if observed is None else observed
    claude = claude_rows(results, sessions, observed=observed, now=now, include_fable=fable)
    claude = with_masters(claude + api_rows(ClaudeApiSource(sessions), "claude", now), _masters("claude"), sessions)
    claude = with_master_routes(claude, _master_routes())
    holds = {harness: reservation.current(harness, os.environ) for harness in (("claude",) if fable else HARNESSES)}
    rows = with_reservations(claude + ([] if fable else _codex(now)), holds, now)
    table = _render_live(rows, sessions, now, fable, current)
    return "\n".join([table, *(f"{row.agent} {row.account}: {row.reserved}" for row in rows if row.reserved)])


def current_observations(cached: list[tuple[float, ProbeResult]]) -> list[tuple[float, ProbeResult]]:
    if not cached:
        return []
    newest = max(at for at, _ in cached)
    return [(at, result) for at, result in cached if newest - at <= RETIRED_AFTER_S]


def _page_quota(now: float) -> dict[str, Any]:
    from hooks.context import account_sessions
    from scripts import claude_quota_balancer, codex_router
    from scripts.routing.claude_api import ClaudeApiSource
    from scripts.routing.codex_api import CodexApiSource

    tokens = {
        credential.account
        for credential in claude_quota_balancer.discover_credentials(router_environ(dict(os.environ)))
    }
    cached = current_observations(
        [(at, r) for at, r in claude_quota_balancer.cached_observations() if not tokens or r.account in tokens]
    )
    observed = {result.account: at for at, result in cached}
    pool = codex_router.CodexAccountSource().pool(os.environ)
    live = account_sessions.sessions_by_account()
    codex_live = account_sessions.codex_sessions_by_account()
    elsewhere = codex_router.routed_live(pool, codex_live, os.environ)
    quotas = codex_router.quotas(pool + elsewhere, os.environ)
    claude = claude_rows([result for _, result in cached], live, "cached", observed, now)
    claude += api_rows(ClaudeApiSource(live), "claude", now)
    codex = codex_rows(pool + elsewhere, quotas, codex_live, now, identities=fingerprints(pool + elsewhere, os.environ))
    rows = claude + with_unrouted(without_routing(codex, elsewhere), os.environ, codex_live, now)
    rows += api_rows(CodexApiSource(codex_live), "codex", now)
    rows = with_masters(rows, _masters(), live)
    return {"probed_at": max(observed.values(), default=None), "rows": [asdict(row) for row in rows]}


def page_quota(now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    if not _page_cache or now - _page_cache["at"] >= PAGE_TTL_S:
        _page_cache.update(at=now, quota=_page_quota(now))
    return _page_cache["quota"]


def refresh_page_quota(probe: Callable[[], str], now: float | None = None) -> str:
    with _refresh_lock:
        now = time.time() if now is None else now
        if "at" in _last_refresh and now - _last_refresh["at"] < REFRESH_MIN_S:
            return ""
        error = probe()
        if not error:
            _last_refresh["at"] = now
            _page_cache.clear()
        return error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks quota", description="Quota left for every agent harness")
    parser.add_argument("--json", action="store_true", help="Print rows as JSON")
    parser.add_argument(
        "--refresh", action="store_true", help="Probe every Claude and Codex account instead of using the cache"
    )
    parser.add_argument("--timeout", type=float, default=60.0, help="Seconds per Claude account probe")
    args = parser.parse_args(argv)
    from hooks.context.account_sessions import sessions_by_account

    now = time.time()
    rows = _claude(args.refresh, args.timeout) + _codex(now, force=args.refresh)
    if args.json:
        print(json.dumps([{**asdict(row), "harness": row.agent} for row in rows], indent=2))
    elif rows:
        print(_render_live(rows, sessions_by_account(), now))
    else:
        print("agentihooks quota: no Claude account and no Codex session log found", file=sys.stderr)
    return 0 if rows else 1
