"""Quota policy: what a session does when its own quota runs out.

The decision is code, not judgment. Inputs are this session's rate limits (the
statusline snapshot), the router cache for every other account and the live
session count per account. Outcomes:

- handoff: another account has room; move the task there with a handoff.
- stop: nothing has room; stop and tell the operator.
- push: the operator said "keep pushing"; continue to 100%.
"""

import hashlib
import math
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks import state_file
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.compat import fcntl
from hooks.config import (
    AGENTIHOOKS_HOME,
    QUOTA_HANDOFF_MIN_LEFT,
    QUOTA_HANDOFF_WEEK_PCT,
    QUOTA_POLICY_ENABLED,
    QUOTA_RESERVE_ACCOUNTS,
    QUOTA_USAGE_STALE_SEC,
    QUOTA_WARN_WEEK_PCT,
)
from hooks.context import host_masters, quota_refresh

if TYPE_CHECKING:
    from scripts.claude_quota_balancer import ProbeResult
    from scripts.routing.reservation import SlotGate

MIN_ROUTING_LEFT = 5.0
STOP_WEEK_PCT = 95.0
PUSH_SIGNALS = ["keep pushing", "push to 100", "push until 100", "burn it to 100"]
RESET_TOLERANCE_S = 600
LIVE_MASTERS = "live-masters"
LIVE_MASTERS_KEPT_S = 86_400.0
SILENT_S = 120.0
ORDER = "quota-order"
ORDER_KEPT_S = 86_400.0


@dataclass(frozen=True)
class Candidate:
    account: str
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
        return max(0.0, 100.0 - self.week_used)


@dataclass(frozen=True)
class Decision:
    action: str
    trigger: str
    account: str
    week_used: float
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
    week_used: float,
    week_reset: float | None,
    others: list[Candidate],
    push: bool,
    week_pct: float = QUOTA_HANDOFF_WEEK_PCT,
    min_left: float = QUOTA_HANDOFF_MIN_LEFT,
    reserve: frozenset[str] = QUOTA_RESERVE_ACCOUNTS,
) -> Decision | None:
    if account == "api" or week_used < week_pct:
        return None

    api = next((c for c in others if c.account == "api" and not c.full()), None)
    pool = [c for c in others if c.account not in (account, "api") and not c.reserved and c.week_used < week_pct]
    open_slots = [c for c in pool if not c.full() and c.routing_left >= MIN_ROUTING_LEFT]
    unreserved = [c for c in open_slots or pool if c.account not in reserve and c.routing_left >= MIN_ROUTING_LEFT]
    pool = unreserved or pool
    good = [c for c in pool if c.routing_left >= min_left]
    viable = [c for c in pool if c.routing_left >= MIN_ROUTING_LEFT]
    best_good = min(good, key=lambda c: (c.full(), -c.routing_left, c.account)) if good else None
    least_bad = min(viable, key=lambda c: (-c.routing_left, c.sessions, c.account)) if viable else None

    def made(action: str, target: Candidate | None = None) -> Decision:
        return Decision(
            action, "week", account, week_used, week_reset, target, tuple(sorted(others, key=lambda c: c.account))
        )

    target = best_good or least_bad
    if target:
        return made("handoff", target)
    return made("handoff", api) if api and not push else made("push" if push else "stop")


def _codex_windows(session_id: str) -> tuple[float, float | None] | None:
    from scripts.codex_quota import session_quota

    quota = session_quota(dict(os.environ), session_id) if session_id else None
    now = time.time()
    if quota is None or quota.seven_day.used is None or now - quota.observed_at > QUOTA_USAGE_STALE_SEC:
        return None
    week = quota.seven_day
    return (_effective(week.used, week.resets_at, now), week.resets_at)


def _session_windows(session_id: str) -> tuple[float, float | None] | None:
    if os.environ.get("AGENTIHOOKS_TARGET") == "codex":
        return _codex_windows(session_id)
    from hooks.context.quota_usage import _load_native

    week = (_load_native(session_id) or {}).get("seven_day") or {}
    if not isinstance(week.get("used_percentage"), (int, float)):
        return None
    week_reset = week.get("resets_at") if isinstance(week.get("resets_at"), (int, float)) else None
    return (_effective(float(week["used_percentage"]), week_reset, time.time()), week_reset)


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
        week = _effective(result.seven_day.used, result.seven_day.resets_at, now)
        if week is None or result.provider_status == "rejected":
            continue
        fresh = session_bands.fresh(observed_at, now)
        cap = session_bands.week_cap(100.0 - week) if fresh else None
        candidates.append(Candidate(result.account, week, sessions.get(result.account, 0), observed_at, cap))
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
        candidates.append(Candidate(name, week, sessions.get(name, 0), quota.observed_at, cap))
    return candidates


def _api_accounts(sessions: dict[str, int]) -> list[Candidate]:
    from hooks.context.account_sessions import codex_sessions_by_account
    from scripts.routing import claude_api, codex_api, place

    harness = os.environ.get("AGENTIHOOKS_TARGET", "claude")
    counts = codex_sessions_by_account() if harness == "codex" else sessions
    source = codex_api.CodexApiSource(counts) if harness == "codex" else claude_api.ClaudeApiSource(counts)
    now = time.time()
    slots, _ = place.api_side(source, harness, os.environ, now)
    return [Candidate(slot.account, None, slot.sessions, now, slot.cap) for slot in slots]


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
    week_used, week_reset = windows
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
    if week_used < min(floors):
        return None
    gate = reservation.slot_gate(harness, os.environ)
    held = _held(gate, session_id)
    ceiling = _own_ceiling(held, account, reservation.is_master_session(os.environ), master_seat)
    if primary_ceiling is not None:
        ceiling = primary_ceiling if ceiling is None else min(ceiling, primary_ceiling)
    week_pct = QUOTA_HANDOFF_WEEK_PCT if ceiling is None else min(QUOTA_HANDOFF_WEEK_PCT, ceiling)
    if week_used < week_pct:
        return None
    sessions = sessions_by_account()
    subscriptions = (
        _codex_accounts() if harness == "codex" else _other_accounts(sessions, fleet_observations(os.environ))
    )
    others = reserved(subscriptions, gate) + _api_accounts(sessions) + _login_accounts(os.environ)
    inputs = {
        "account": account,
        "week_used": week_used,
        "week_reset": week_reset,
        "push": push_active(session_id),
    }
    decision = decide_reserved(ceiling, others=master_targets(others, os.environ), **inputs)
    if master_seat and ceiling is not None and decision and decision.action == "stop":
        return decide_reserved(ceiling, others=[c for c in others if c.account != "api"], **inputs)
    return decision


def _master(environ: "os._Environ[str] | dict[str, str]") -> bool:
    from scripts.routing import reservation

    return str(environ.get(reservation.AGENT_NAME)).startswith((reservation.MASTER_NAME, reservation.SLAVE_NAME))


def master_targets(candidates: list[Candidate], environ) -> list[Candidate]:
    if not _master(environ):
        return candidates
    return [c for c in candidates if c.login]


def _login_accounts(environ: "os._Environ[str] | dict[str, str]") -> list[Candidate]:
    from scripts import master_claude_login, master_logins
    from scripts.routing import reservation

    if not _master(environ):
        return []
    now = time.time()
    found = []
    for account in master_claude_login.free(environ[reservation.AGENT_NAME]):
        _, week, observed = master_logins.usage(account, now)
        found.append(Candidate(account, week, 0, observed, 1, login=True))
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
    """The gate a running worker is judged by. After a failed look up of the live masters the newest answer any session
    of the host got in the last two minutes counts. Without one the accounts of the session's last answer stay, for
    under two minutes from the first failure; from then on, or when the session can keep no state, the gate's own wide
    hold counts with them."""
    now = time.time()
    if gate.answered:
        host_masters.note(gate.harness, gate.accounts, now, os.environ)
    else:
        log("live masters look up failed", {"session_id": session_id, "error": gate.failure})
    if not session_id:
        return gate

    def note(kept: dict[str, Any]) -> None:
        if gate.answered:
            kept.clear()
            kept["accounts"] = sorted(gate.accounts)
        else:
            kept.setdefault("silent_since", now)

    state_file.update(LIVE_MASTERS, session_id, LIVE_MASTERS_KEPT_S, note)
    if gate.answered:
        return gate
    if (shared := host_masters.newest(gate.harness, now, SILENT_S, os.environ)) is not None:
        return replace(gate, accounts=shared)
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
    forget_told(session_id)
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
    return f"7-day quota {d.week_used:.1f}% used (limit {d.week_limit:g}%)"


def _others_text(d: Decision) -> str:
    rows = [c for c in d.others if c.account != d.account]
    if not rows:
        return "no other account is configured; handoffs need at least 2 accounts"
    return "; ".join(
        f"api {c.sessions}/{c.cap} sessions"
        if c.account == "api"
        else f"{c.account} {_pct(c.routing_left)} left (7d {_pct(c.week_used)} used, "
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


def render(d: Decision, session_id: str, cwd: str) -> str:
    from hooks.context.context_recycle import quick_instructions
    from scripts.quick.member import find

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
    if d.action == "handoff" and d.target and (quick := find(os.environ)):
        return (
            f"QUOTA HANDOFF REQUIRED — {head}\n"
            f"Policy decision (deterministic): hand this seat to its successor now. It starts in this pane, under the "
            f"same name and on an account with room.\n"
            f"Write a handoff document {quick_instructions(quick)} Once that command accepted your handoff this order "
            f"is done, even when it shows again."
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
            else f"Router cache: {t.account} has {_pct(t.routing_left)} left ("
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
    reset = d.week_reset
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


def _order_key(d: Decision) -> list[str]:
    """What the steps of an order depend on; which subscription account has room changes none of them."""
    return [d.action, d.account or "", "api" if d.target and d.target.account == "api" else ""]


def _reminder(d: Decision) -> str:
    name = "QUOTA HANDOFF REQUIRED" if d.action == "handoff" else "QUOTA STOP"
    return (
        f"{name} — {_trigger_text(d)} on {d.account or 'this login'}. This order still stands: carry out now what it "
        f"said earlier in this conversation, unless you already did."
    )


def _directive(d: Decision, session_id: str, cwd: str, agent_id: str = "") -> str:
    """The directive for one decision, whole until claim_told says so, kept on record until its quota is refreshed.

    A sub agent never saw what its parent was told, so it always gets the whole text and leaves the record alone.
    """
    quota_refresh.told(session_id, {"seven_day": (d.week_used, d.week_limit)}, time.time())
    order = render(d, session_id, cwd)
    if not session_id or agent_id:
        return order
    key = _order_key(d)
    kept = state_file.read(ORDER, session_id, ORDER_KEPT_S)
    if kept.get("key") == key and kept.get("told"):
        return _reminder(d)
    sent = {"key": key, "told": False, "text": _text_digest(order)}
    state_file.update(ORDER, session_id, ORDER_KEPT_S, lambda state: state.update(sent))
    return order


def _text_digest(order: str) -> str:
    return hashlib.sha256(order.encode()).hexdigest()


def claim_told(session_id: str, order: str) -> None:
    """Record that this whole order went out, unless another hook process has put a different one on record since."""

    def tell(state: dict[str, Any]) -> None:
        if state.get("text") == _text_digest(order):
            state["told"] = True

    if session_id:
        state_file.update(ORDER, session_id, ORDER_KEPT_S, tell)


def claim_shown(payload: dict[str, Any], order: str | None, context: str) -> None:
    """Claim an order that went out whole before a tool call; the call of a sub agent uses nothing up."""
    from hooks.targets.capabilities import can_inject_context

    if order and order in context and not payload.get("agent_id") and can_inject_context("PreToolUse"):
        claim_told(payload.get("session_id", ""), order)


def forget_told(session_id: str) -> None:
    """Send the order whole again, because the conversation that held it was compacted or ended."""
    if session_id:
        state_file.drop(ORDER, session_id)


def _spoken(decision: Decision | None) -> Decision | None:
    if decision is not None and decision.action == "stop" and decision.week_used < STOP_WEEK_PCT:
        return None
    return decision


def pretool(session_id: str, tool_name: str, cwd: str, agent_id: str = "") -> tuple[str | None, str | None]:
    """(block_reason, context) for one tool call."""
    blocked = handed_off_block(session_id)
    if blocked:
        return blocked, None
    d = _spoken(evaluate(session_id))
    if d is None or d.action == "push":
        return None, None
    return None, _directive(d, session_id, cwd, agent_id)


def prompt_context(session_id: str, cwd: str) -> str | None:
    blocked = handed_off_block(session_id)
    if blocked:
        return blocked
    d = _spoken(evaluate(session_id))
    if d is None:
        return early_warning(session_id)
    if d.action == "push":
        return f"QUOTA PUSH — {_trigger_text(d)}; the operator said to keep pushing on this account until 100%."
    order = _directive(d, session_id, cwd)
    claim_told(session_id, order)
    return order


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
    from scripts.quick.member import find

    move = (
        "tells this seat to hand off in its own pane, on another account."
        if find(os.environ)
        else "moves this conversation to another account with a handoff that resumes it."
    )
    return (
        f"QUOTA WARNING — Codex account {account} has {_pct(100 - used)} of its {window} quota left "
        f"({_pct(used)} used); it resets {reset_when(reset)}. Tell the operator now. Nothing is blocked: at {hard:g}% "
        f"used the quota policy {move}"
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
    week_used, week_reset = windows
    window = quota_refresh.LABELS["seven_day"]
    if week_used < QUOTA_WARN_WEEK_PCT:
        _arm_again(account, window)
        return None
    if week_used >= QUOTA_HANDOFF_WEEK_PCT or not _claim_warning(account, window, week_reset):
        return None
    quota_refresh.told(session_id, {"seven_day": (week_used, QUOTA_WARN_WEEK_PCT)}, time.time())
    return _warning_text(account, window, week_used, week_reset, QUOTA_HANDOFF_WEEK_PCT)


def posttool_context(session_id: str, tool_name: str | None, cwd: str, agent_id: str = "") -> str | None:
    if not QUOTA_POLICY_ENABLED:
        return None
    _, directive = pretool(session_id, tool_name, cwd, agent_id)
    if directive and not agent_id:
        claim_told(session_id, directive)
    return directive or early_warning(session_id)
