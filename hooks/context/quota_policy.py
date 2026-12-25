"""Quota policy: what a session does when its own quota runs out.

The decision is code, not judgment. Inputs are this session's rate limits (the
statusline snapshot), the router cache for every other account and the live
session count per account. Outcomes:

- handoff: another account has room; move the task there with a handoff.
- wait: only the 5-hour window is spent and the week still has room; schedule
  a wake for the reset and stop.
- stop: nothing has room; stop and tell the operator.
- push: the operator said "keep pushing"; continue to 100%.
"""

import math
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks import state_file
from hooks.compat import fcntl
from hooks.config import (
    AGENTIHOOKS_HOME,
    QUOTA_HANDOFF_5H_PCT,
    QUOTA_HANDOFF_MIN_LEFT,
    QUOTA_HANDOFF_WEEK_PCT,
    QUOTA_POLICY_ENABLED,
    QUOTA_RESERVE_ACCOUNTS,
    QUOTA_USAGE_STALE_SEC,
    QUOTA_WAIT_MIN_WEEK_LEFT,
    QUOTA_WARN_5H_PCT,
    QUOTA_WARN_WEEK_PCT,
)
from hooks.context import quota_refresh

if TYPE_CHECKING:
    from scripts.claude_quota_balancer import ProbeResult
    from scripts.routing.reservation import SlotGate

MIN_ROUTING_LEFT = 5.0
PUSH_SIGNALS = ["keep pushing", "push to 100", "push until 100", "burn it to 100"]
RESET_TOLERANCE_S = 600
LIVE_MASTERS = "live-masters"
LIVE_MASTERS_KEPT_S = 86_400.0
SILENT_S = 120.0


@dataclass(frozen=True)
class Candidate:
    account: str
    five_used: float | None
    week_used: float | None
    sessions: int
    observed_at: float
    cap: int | None = None
    reserved: bool = False
    login: bool = False

    def full(self) -> bool:
        return self.cap is not None and self.sessions >= self.cap

    @property
    def routing_left(self) -> float:
        return max(0.0, 100.0 - max(self.five_used, self.week_used))


@dataclass(frozen=True)
class Decision:
    action: str
    trigger: str
    account: str
    five_used: float
    week_used: float
    five_reset: float | None
    week_reset: float | None
    target: Candidate | None
    others: tuple[Candidate, ...]
    week_limit: float = QUOTA_HANDOFF_WEEK_PCT


def _effective(used: float | None, resets_at: float | None, now: float) -> float | None:
    if used is None:
        return None
    return 0.0 if resets_at is not None and resets_at <= now else used


def decide(
    *,
    account: str,
    five_used: float,
    week_used: float,
    five_reset: float | None,
    week_reset: float | None,
    others: list[Candidate],
    push: bool,
    five_pct: float = QUOTA_HANDOFF_5H_PCT,
    week_pct: float = QUOTA_HANDOFF_WEEK_PCT,
    min_left: float = QUOTA_HANDOFF_MIN_LEFT,
    wait_min_week_left: float = QUOTA_WAIT_MIN_WEEK_LEFT,
    reserve: frozenset[str] = QUOTA_RESERVE_ACCOUNTS,
) -> Decision | None:
    if account == "api":
        return None
    week_hit = week_used >= week_pct
    five_hit = five_used >= five_pct
    if not (week_hit or five_hit):
        return None

    api = next((c for c in others if c.account == "api" and not c.full()), None)
    pool = [
        c
        for c in others
        if c.account not in (account, "api") and not c.reserved and c.five_used < five_pct and c.week_used < week_pct
    ]
    open_slots = [c for c in pool if not c.full() and c.routing_left >= MIN_ROUTING_LEFT]
    unreserved = [c for c in open_slots or pool if c.account not in reserve and c.routing_left >= MIN_ROUTING_LEFT]
    pool = unreserved or pool
    good = [c for c in pool if c.routing_left >= min_left]
    viable = [c for c in pool if c.routing_left >= MIN_ROUTING_LEFT]
    best_good = min(good, key=lambda c: (c.full(), -c.routing_left, c.account)) if good else None
    least_bad = min(viable, key=lambda c: (-c.routing_left, c.sessions, c.account)) if viable else None

    def made(action: str, trigger: str, target: Candidate | None = None) -> Decision:
        return Decision(
            action,
            trigger,
            account,
            five_used,
            week_used,
            five_reset,
            week_reset,
            target,
            tuple(sorted(others, key=lambda c: c.account)),
        )

    if week_hit:
        trigger = "week"
        target = best_good or least_bad
        if target:
            return made("handoff", trigger, target)
    else:
        trigger = "five_hour"
        if best_good:
            return made("handoff", trigger, best_good)
        if 100.0 - week_used >= wait_min_week_left and five_reset is not None:
            return made("handoff", trigger, api) if api and not push else made("push" if push else "wait", trigger)
        if least_bad:
            return made("handoff", trigger, least_bad)
    return made("handoff", trigger, api) if api and not push else made("push" if push else "stop", trigger)


def _codex_windows(session_id: str) -> tuple[float, float, float | None, float | None] | None:
    from scripts.codex_quota import session_quota

    quota = session_quota(dict(os.environ), session_id) if session_id else None
    now = time.time()
    if quota is None or quota.seven_day.used is None or now - quota.observed_at > QUOTA_USAGE_STALE_SEC:
        return None
    week = quota.seven_day
    return (0.0, _effective(week.used, week.resets_at, now), None, week.resets_at)


def _session_windows(session_id: str) -> tuple[float, float, float | None, float | None] | None:
    if os.environ.get("AGENTIHOOKS_TARGET") == "codex":
        return _codex_windows(session_id)
    from hooks.context.quota_usage import _load_native

    limits = _load_native(session_id) or {}
    five, week = limits.get("five_hour") or {}, limits.get("seven_day") or {}
    if not isinstance(week.get("used_percentage"), (int, float)):
        return None
    five_used = five.get("used_percentage")
    now = time.time()
    five_reset = five.get("resets_at") if isinstance(five.get("resets_at"), (int, float)) else None
    week_reset = week.get("resets_at") if isinstance(week.get("resets_at"), (int, float)) else None
    return (
        _effective(float(five_used), five_reset, now) if isinstance(five_used, (int, float)) else 0.0,
        _effective(float(week["used_percentage"]), week_reset, now),
        five_reset,
        week_reset,
    )


def _other_accounts(sessions: dict[str, int], fleet: Iterable[tuple[float, "ProbeResult"]] = ()) -> list[Candidate]:
    from scripts import operator_env, session_bands
    from scripts.claude_quota_balancer import cached_observations, discover_credentials

    environ = dict(os.environ)
    operator_env.fill(environ)
    current = {credential.account for credential in discover_credentials(environ)}
    now = time.time()
    newest = {}
    for observed_at, result in [*cached_observations(), *fleet]:
        if result.account not in current:
            continue
        if observed_at >= newest.get(result.account, (observed_at,))[0]:
            newest[result.account] = (observed_at, result)
    candidates = []
    for observed_at, result in newest.values():
        five = _effective(result.five_hour.used, result.five_hour.resets_at, now) or 0.0
        week = _effective(result.seven_day.used, result.seven_day.resets_at, now)
        if week is None or result.provider_status == "rejected":
            continue
        fresh = session_bands.fresh(observed_at, now)
        cap = session_bands.cap(100.0 - five, 100.0 - week) if fresh else None
        candidates.append(Candidate(result.account, five, week, sessions.get(result.account, 0), observed_at, cap))
    return candidates


def _codex_accounts() -> list[Candidate]:
    from hooks.context.account_sessions import codex_sessions_by_account
    from scripts import codex_router

    environ = dict(os.environ)
    sessions = codex_sessions_by_account()
    pool = codex_router.CodexAccountSource().pool(environ)
    now = time.time()
    candidates = []
    for name, quota in codex_router.quotas(pool, environ).items():
        if quota is None or quota.seven_day.used is None:
            continue
        week = _effective(quota.seven_day.used, quota.seven_day.resets_at, now)
        cap = codex_router.account_cap(quota, now)
        candidates.append(Candidate(name, 0.0, week, sessions.get(name, 0), quota.observed_at, cap))
    return candidates


def _api_accounts(sessions: dict[str, int]) -> list[Candidate]:
    from hooks.context.account_sessions import codex_sessions_by_account
    from scripts.routing import claude_api, codex_api, place

    harness = os.environ.get("AGENTIHOOKS_TARGET", "claude")
    counts = codex_sessions_by_account() if harness == "codex" else sessions
    source = codex_api.CodexApiSource(counts) if harness == "codex" else claude_api.ClaudeApiSource(counts)
    now = time.time()
    slots, _ = place.api_side(source, harness, os.environ, now)
    return [Candidate(slot.account, None, None, slot.sessions, now, slot.cap) for slot in slots]


def evaluate(session_id: str) -> Decision | None:
    from hooks.context.account_sessions import agent_pid, session_account, sessions_by_account
    from scripts.quick.member import explicit_authentication
    from scripts.routing import reservation
    from scripts.swarm_v2.quota import fleet_observations

    if os.environ.get("AH_ROUTE_API") or explicit_authentication(session_id, os.environ):
        return None
    windows = _session_windows(session_id)
    if windows is None:
        return None
    five_used, week_used, five_reset, week_reset = windows
    harness = "codex" if os.environ.get("AGENTIHOOKS_TARGET") == "codex" else "claude"
    account = session_account(agent_pid())
    master_seat = _master(os.environ)
    primary_ceiling = (
        reservation.primary_login_ceiling(account, os.environ) if master_seat and harness == "claude" else None
    )
    floors = [
        QUOTA_HANDOFF_WEEK_PCT,
        100 - reservation.WORKER_WEEK_LEFT,
        *([primary_ceiling] if primary_ceiling is not None else []),
    ]
    if five_used < QUOTA_HANDOFF_5H_PCT and week_used < min(floors):
        return None
    gate = reservation.slot_gate(harness, os.environ)
    held = _held(gate, session_id)
    ceiling = _own_ceiling(held, account, reservation.is_master_session(os.environ), master_seat)
    if primary_ceiling is not None:
        ceiling = primary_ceiling if ceiling is None else min(ceiling, primary_ceiling)
    week_pct = QUOTA_HANDOFF_WEEK_PCT if ceiling is None else min(QUOTA_HANDOFF_WEEK_PCT, ceiling)
    if five_used < QUOTA_HANDOFF_5H_PCT and week_used < week_pct:
        return None
    sessions = sessions_by_account()
    subscriptions = (
        _codex_accounts() if harness == "codex" else _other_accounts(sessions, fleet_observations(os.environ))
    )
    others = reserved(subscriptions, gate) + _api_accounts(sessions) + _login_accounts(os.environ)
    inputs = {
        "account": account,
        "five_used": five_used,
        "week_used": week_used,
        "five_reset": five_reset,
        "week_reset": week_reset,
        "push": push_active(session_id),
    }
    decision = decide_reserved(ceiling, others=master_targets(others, os.environ), **inputs)
    if master_seat and ceiling is not None and decision and (decision.action, decision.trigger) == ("stop", "week"):
        return decide_reserved(ceiling, others=[c for c in others if c.account != "api"], **inputs)
    return decision


def _master(environ: "os._Environ[str] | dict[str, str]") -> bool:
    from scripts.routing import reservation

    return str(environ.get(reservation.AGENT_NAME)).startswith((reservation.MASTER_NAME, reservation.SLAVE_NAME))


def master_targets(candidates: list[Candidate], environ) -> list[Candidate]:
    if not _master(environ):
        return candidates
    return [c for c in candidates if c.login]


def _login_accounts(environ) -> list[Candidate]:
    from scripts import master_claude_login, master_logins
    from scripts.routing import reservation

    if not _master(environ):
        return []
    now = time.time()
    found = []
    for account in master_claude_login.free(environ[reservation.AGENT_NAME]):
        five, week, observed = master_logins.usage(account, now)
        found.append(Candidate(account, five, week, 0, observed, 1, login=True))
    return found


def decide_reserved(ceiling: float | None, *, week_used: float, **inputs) -> Decision | None:
    if ceiling is None or week_used < ceiling:
        return decide(week_used=week_used, **inputs)
    decision = decide(week_used=max(week_used, QUOTA_HANDOFF_WEEK_PCT), **inputs)
    return decision and replace(decision, week_used=week_used, week_limit=ceiling)


def _own_ceiling(gate: "SlotGate", account: str, master: bool, master_seat: bool = False) -> float | None:
    from scripts.routing import reservation
    from scripts.routing.slots import account_key

    if master_seat:
        return reservation.MASTER_LEAVES
    if master or account_key(account) not in gate.accounts:
        return None
    return 100 - reservation.WORKER_WEEK_LEFT


def _held(gate: "SlotGate", session_id: str) -> "SlotGate":
    """The gate a running worker is judged by. A failed look up of the live masters keeps the accounts of the session's
    last answered one, for under two minutes from the first failure; from then on, or when the session can keep no
    state, the gate's own wide hold counts with them."""
    if not session_id:
        return gate
    now = time.time()

    def note(kept: dict[str, Any]) -> None:
        if gate.answered:
            kept.clear()
            kept["accounts"] = sorted(gate.accounts)
        else:
            kept.setdefault("silent_since", now)

    state_file.update(LIVE_MASTERS, session_id, LIVE_MASTERS_KEPT_S, note)
    if gate.answered:
        return gate
    kept = state_file.read(LIVE_MASTERS, session_id, LIVE_MASTERS_KEPT_S)
    last = frozenset[str](kept.get("accounts", ()))
    waiting = 0 <= now - kept.get("silent_since", -math.inf) < SILENT_S
    return replace(gate, accounts=last if waiting else gate.accounts | last)


def reserved(candidates: list[Candidate], gate: "SlotGate") -> list[Candidate]:
    return [
        replace(c, reserved=True) if c.week_used is not None and gate.closes(c.account, 100 - c.week_used) else c
        for c in candidates
    ]


def _push_path(session_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)
    return AGENTIHOOKS_HOME / "quota_policy" / f"{safe}.push"


def push_active(session_id: str) -> bool:
    return bool(session_id) and _push_path(session_id).exists()


def record_push_signal(session_id: str, prompt: str) -> bool:
    from hooks.context.ci_manifesto import _signal_match

    if not session_id or not _signal_match(prompt, PUSH_SIGNALS):
        return False
    path = _push_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(time.time()), encoding="utf-8")
    return True


def clear_session_state(session_id: str) -> None:
    if session_id:
        _push_path(session_id).unlink(missing_ok=True)
        state_file.drop(LIVE_MASTERS, session_id)
    quota_refresh.sweep(time.time())


def _pct(value: float) -> str:
    return f"{value:.0f}%"


def reset_when(epoch: float | None) -> str:
    if epoch is None:
        return "unknown"
    local = datetime.fromtimestamp(epoch).astimezone()
    span = max(0, int(epoch - time.time()))
    hours, minutes = divmod(span // 60, 60)
    return f"{local.strftime('%a %H:%M %Z')} (in {hours}h{minutes:02d}m)"


def _trigger_text(d: Decision) -> str:
    if d.trigger == "week":
        return f"7-day quota {d.week_used:.1f}% used (limit {d.week_limit:g}%)"
    return f"5-hour quota {d.five_used:.1f}% used (limit {QUOTA_HANDOFF_5H_PCT:g}%)"


def _others_text(d: Decision) -> str:
    rows = [c for c in d.others if c.account != d.account]
    if not rows:
        return "no other account is configured; handoffs need at least 2 accounts"
    return "; ".join(
        f"api {c.sessions}/{c.cap} sessions"
        if c.account == "api"
        else f"{c.account} {_pct(c.routing_left)} left (5h {_pct(c.five_used)}, 7d {_pct(c.week_used)} used, "
        f"{c.sessions}/{c.cap if c.cap is not None else 'unknown'} sessions)"
        for c in rows
    )


def _repo_slug(cwd: str) -> str:
    """Return the repo name for cwd; a linked worktree keeps its repo name one level up."""
    path = Path(cwd or os.getcwd())
    for parent in (path, *path.parents):
        git = parent / ".git"
        if git.is_file():
            return parent.parent.name
        if git.is_dir():
            return parent.name
    return path.name or "session"


def _wait_command(reset: float, session_id: str, swarm: str | None) -> str:
    at = datetime.fromtimestamp(reset).astimezone().isoformat()
    if swarm:
        minutes = min(60, max(1, math.ceil((reset - time.time()) / 60)))
        return (
            f'agentihooks swarm {swarm} wait {minutes} --reason "quota reset at {at}"\n'
            "If this wait ends before the reset time in its reason, declare another bounded wait "
            "until that time, even if QUOTA WAIT no longer appears."
        )
    return (
        f'agentihooks timer add --at "{at}" --session "{session_id}" '
        '"The 5-hour quota window has reset. Continue the task from where you stopped."'
    )


def render(d: Decision, session_id: str, cwd: str) -> str:
    account = d.account or "this login"
    head = f"{_trigger_text(d)} on {account}."
    swarm = os.environ.get("AGENTIHOOKS_SWARM")
    if d.action == "handoff" and d.target and swarm:
        return (
            f"QUOTA HANDOFF REQUIRED — {head}\n"
            f"Policy decision (deterministic): hand this seat to a successor on another account now.\n"
            f"1. Write your Handoff v2 with the handoff skill.\n"
            f"2. Run: agentihooks swarm {swarm} handoff DOC --reason quota\n"
            f"3. Stop. The tick keeps your seat and task and routes the successor to an account with room."
        )
    if d.action == "handoff" and d.target:
        t = d.target
        age = max(0, int(time.time() - t.observed_at)) // 60
        harness = os.environ.get("AGENTIHOOKS_TARGET", "claude")
        route = " -- --route api" if t.account == "api" else ""
        resume = f" --resume {session_id}" if harness == "codex" and not route else ""
        agent = f" --agent {harness}" if route or resume else ""
        kept = "The new session resumes this conversation on that account. " if resume else ""
        status = (
            f"Api slot: {t.sessions}/{t.cap} sessions; subscription windows do not apply. "
            if route
            else f"Router cache: {t.account} has {_pct(t.routing_left)} left (5h {_pct(t.five_used)}, "
            f"7d {_pct(t.week_used)} used, {t.sessions}/{t.cap if t.cap is not None else 'unknown'} sessions, "
            f"observed {age}m ago); the new terminal re-probes and picks the final account. "
        )
        slug = _repo_slug(cwd)
        doc = Path.home() / "scratchpad" / slug / "handoff" / f"{session_id}.md"
        name = f"{slug}-handoff-{time.strftime('%H%M')}"
        return (
            f"QUOTA HANDOFF REQUIRED — {head}\n"
            f"Policy decision (deterministic): move this task to another account now. "
            f"{status}{kept}\n"
            f"1. Write the handoff document to {doc}: goal, done so far (commits, PRs, evidence), "
            f"in progress, exact next steps, repo/worktree/branch, open risks, the operator's standing "
            f"instructions.\n"
            f'2. Run: agentihooks init-agent --handoff{agent} --dir "{cwd}" --name "{name}" --prompt-file "{doc}"{resume}{route}\n'
            f"3. handoff=done: tell the operator which account and terminal took over, then stop; "
            f"this terminal closes when you stop. "
            f"handoff=failed: stop and report the failure to the operator."
        )
    if d.action == "wait":
        reset = (d.five_reset or time.time()) + 120
        advice = (
            "Ask through the inbox for a master login slot added with agentihooks claude login --master; "
            f"this session waits until the reset at {reset_when(d.five_reset)}, then stop. "
            if _master(os.environ)
            else f"Tell the operator this session waits until the reset at {reset_when(d.five_reset)}, then stop. "
        )
        return (
            f"QUOTA WAIT — {head} The 7-day window still has {_pct(100 - d.week_used)} left and no other "
            f"account qualifies ({_others_text(d)}).\n"
            f"1. Run: {_wait_command(reset, session_id, swarm)}\n"
            f"2. {advice}"
            f"Tools are not blocked."
        )
    reset = d.week_reset if d.trigger == "week" else d.five_reset
    prefix = "AH_CX_TOKEN_" if os.environ.get("AGENTIHOOKS_TARGET") == "codex" else "AH_CC_TOKEN_"
    advice = (
        "Stop working and ask through the inbox for a master login slot added with "
        "agentihooks claude login --master. Tools are not blocked."
        if _master(os.environ)
        else f"Stop working and tell the operator to add another {prefix}<slug> account, or to say "
        '"keep pushing" to continue on this account until 100%. Tools are not blocked.'
    )
    return f"QUOTA STOP — {head} Resets {reset_when(reset)}. No other account has room: {_others_text(d)}.\n{advice}"


def handed_off_block(session_id: str) -> str | None:
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import session_status
    from hooks.lifecycle import handoff_close

    info = session_status(session_id)
    resumed = bool(session_id) and handoff_close.handoff_record(agent_pid(), session_id).exists()
    if info.get("status") != "handed_off" and not resumed:
        return None
    return (
        f"BLOCKED: this session handed its task off to account {info.get('handed_off_to') or '?'} at "
        f"{info.get('handed_off_at') or '?'}. Stop working here and tell the operator where the work continues."
    )


def _directive(d: Decision, session_id: str, cwd: str) -> str:
    """The directive for one decision, kept on record until its quota is refreshed."""
    week = d.trigger == "week"
    used, level = (d.week_used, d.week_limit) if week else (d.five_used, QUOTA_HANDOFF_5H_PCT)
    quota_refresh.told(session_id, {"seven_day" if week else "five_hour": (used, level)}, time.time())
    return render(d, session_id, cwd)


def pretool(session_id: str, tool_name: str, cwd: str) -> tuple[str | None, str | None]:
    """(block_reason, context) for one tool call."""
    blocked = handed_off_block(session_id)
    if blocked:
        return blocked, None
    d = evaluate(session_id)
    if d is None or d.action == "push":
        return None, None
    return None, _directive(d, session_id, cwd)


def prompt_context(session_id: str, cwd: str) -> str | None:
    blocked = handed_off_block(session_id)
    if blocked:
        return blocked
    d = evaluate(session_id)
    if d is None:
        return early_warning(session_id)
    if d.action == "push":
        return f"QUOTA PUSH — {_trigger_text(d)}; the operator said to keep pushing on this account until 100%."
    return _directive(d, session_id, cwd)


def _claim_path(account: str, window: str) -> Path:
    return AGENTIHOOKS_HOME / "quota_policy" / "warned" / f"codex-{account}-{window}"


def _arm_again(account: str, window: str) -> None:
    """Drop the claim of a warning whose window is back below its level, once it is older than any reading in use."""
    path = _claim_path(account, window)
    if path.exists() and time.time() - path.stat().st_mtime > QUOTA_USAGE_STALE_SEC:
        path.unlink(missing_ok=True)


def _claim_warning(account: str, window: str, reset: float | None) -> bool:
    path = _claim_path(account, window)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        seen = handle.read().strip()
        current = reset or 0.0
        if seen and abs(float(seen) - current) < RESET_TOLERANCE_S:
            return False
        handle.truncate(0)
        handle.write(str(current))
    return True


def _warning_text(account: str, window: str, used: float, reset: float | None, hard: float) -> str:
    return (
        f"QUOTA WARNING — Codex account {account} has {_pct(100 - used)} of its {window} quota left "
        f"({_pct(used)} used); it resets {reset_when(reset)}. Tell the operator now. Nothing is blocked: at {hard:g}% "
        f"used the quota policy moves this conversation to another account with a handoff that resumes it."
    )


def early_warning(session_id: str) -> str | None:
    """Warn a Codex session outside a swarm once per account, window and reset, and again after a refresh."""
    from hooks.context.account_sessions import API_ACCOUNT, agent_pid, session_account
    from scripts.quick.member import explicit_authentication

    if os.environ.get("AGENTIHOOKS_TARGET") != "codex" or os.environ.get("AGENTIHOOKS_SWARM"):
        return None
    if explicit_authentication(session_id, os.environ):
        return None
    windows = None if os.environ.get("AH_ROUTE_API") else _session_windows(session_id)
    if windows is None:
        return None
    account = session_account(agent_pid())
    if account == API_ACCOUNT:
        return None
    five_used, week_used, five_reset, week_reset = windows
    texts = list[str]()
    for name, used, reset, warn, hard in (
        ("seven_day", week_used, week_reset, QUOTA_WARN_WEEK_PCT, QUOTA_HANDOFF_WEEK_PCT),
        ("five_hour", five_used, five_reset, QUOTA_WARN_5H_PCT, QUOTA_HANDOFF_5H_PCT),
    ):
        window = quota_refresh.LABELS[name]
        if used < warn:
            _arm_again(account, window)
        elif used < hard and _claim_warning(account, window, reset):
            quota_refresh.told(session_id, {name: (used, warn)}, time.time())
            texts.append(_warning_text(account, window, used, reset, hard))
    return "\n".join(texts) or None


def posttool_context(session_id: str, tool_name: str | None, cwd: str) -> str | None:
    if not QUOTA_POLICY_ENABLED:
        return None
    _, directive = pretool(session_id, tool_name, cwd)
    return directive or early_warning(session_id)
