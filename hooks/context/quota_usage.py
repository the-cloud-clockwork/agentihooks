import contextlib
import json
import logging
import os
import time
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from hooks.compat import fcntl
from hooks.config import AGENTIHOOKS_HOME, QUOTA_USAGE_STALE_SEC
from hooks.context.account_sessions import INTERACTIVE_PREFIX, UNROUTED, environment_account
from scripts.aicode_tokens import atomic_write

FABLE_RETRY_S = 900
CLEAR_S = 7 * 86_400
LOGIN_STORE = "CLAUDE_SECURESTORAGE_CONFIG_DIR"
BANNER_TITLE = "ATTENTION TO QOUTA USAGE"


def _snapshot_path(session_id: str) -> Path:
    safe_id = "".join(character if character.isalnum() or character in "-_" else "_" for character in session_id)
    return AGENTIHOOKS_HOME / "quota_usage" / f"{safe_id}.json"


def _stored(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", data) if isinstance(data, dict) else {}


def strayed(environ: Mapping[str, str]) -> bool:
    """Whether this session was started on a claude ai login whose store, a master login slot, holds another account
    by now: the login was replaced under it, so what it reads belongs to that other account and is filed under none
    until the session ends."""
    from scripts import aicode_tokens

    account, store = environment_account(environ), environ.get(LOGIN_STORE)
    if not store or not environ.get(f"{INTERACTIVE_PREFIX}{account}"):
        return False
    try:
        held = json.loads((Path(store) / ".claude.json").read_bytes())["oauthAccount"]["emailAddress"]
        return aicode_tokens.slug(held).replace("_", "-") != account.replace("_", "-")
    except (OSError, ValueError, KeyError, TypeError):
        return False


def reading_account(environ: Mapping[str, str]) -> str:
    """The account this session's readings are stored under, "" for a login that no router placed and for a session
    whose login was replaced under it by one of another account."""
    account = environ.get("AGENTIHOOKS_ROUTE_ACCOUNT") or environment_account(environ)
    return "" if account == UNROUTED or strayed(environ) else account


def record_rate_limits(
    session_id: str,
    rate_limits: dict[str, Any],
    environ: Mapping[str, str] = os.environ,
    api_ms: float | None = None,
) -> None:
    """Store the session's reading. ``api_ms``, the time spent in model calls, stands still while the status line only
    repaints, so a repaint never makes an old reading new."""
    if not session_id or not isinstance(rate_limits, dict):
        return
    windows = dict[str, Any]()
    for name in ("five_hour", "seven_day", "seven_day_overage_included"):
        window = rate_limits.get(name)
        if not isinstance(window, dict) or not isinstance(window.get("used_percentage"), (int, float)):
            continue
        windows[name] = {
            "used_percentage": float(window["used_percentage"]),
            "resets_at": window.get("resets_at"),
        }
    if not windows:
        return
    path = _snapshot_path(session_id)
    previous = _stored(path)
    if api_ms is not None and previous.get("api_ms") == api_ms:
        return
    repainted = api_ms is not None and "api_ms" not in previous and previous.get("rate_limits") == windows
    snapshot = dict[str, Any](updated_at=previous["updated_at"] if repainted else time.time(), rate_limits=windows)
    if api_ms is not None:
        snapshot["api_ms"] = api_ms
    if account := reading_account(environ):
        snapshot["account"] = account
    elif strayed(environ):
        snapshot["strayed"] = True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    atomic_write(path, json.dumps(snapshot).encode(), 0o600)


_Filed = list[tuple[Path, dict[str, Any]]]
_FILED: ContextVar[list[_Filed] | None] = ContextVar("quota_readings_filed", default=None)


@contextmanager
def one_reading() -> Generator[None]:
    """Open each saved reading once for all accounts until the block ends."""
    token = _FILED.set([])
    try:
        yield
    finally:
        _FILED.reset(token)


def _filed() -> _Filed:
    """Every saved reading that tells its time and its limits, with its file."""
    kept = _FILED.get()
    if kept:
        return kept[0]
    found: _Filed = []
    for path in (AGENTIHOOKS_HOME / "quota_usage").glob("*.json"):
        data = _stored(path)
        with contextlib.suppress(ValueError, TypeError, KeyError):
            if isinstance(data["rate_limits"], dict):
                found.append((path, {**data, "updated_at": float(data["updated_at"])}))
    if kept is not None:
        kept.append(found)
    return found


def _snapshots(account: str) -> list[tuple[float, dict]]:
    return [(data["updated_at"], data["rate_limits"]) for _, data in _filed() if data.get("account") == account]


def clear_ended(now: float, registered: Collection[str]) -> None:
    """Remove the readings older than CLEAR_S, longer than any window they describe, but never that of a registered
    session, whose next repaint would pass for a new reading, nor the newest of an account."""
    kept = {_snapshot_path(session) for session in registered}
    for account in {data["account"] for _, data in _filed() if isinstance(data.get("account"), str)}:
        mine = [(data["updated_at"], path) for path, data in _filed() if data.get("account") == account]
        kept.add(max(mine)[1])
    for path, data in _filed():
        aged = now - data["updated_at"] > CLEAR_S
        if aged and path not in kept and _stored(path).get("updated_at") == data["updated_at"]:
            with contextlib.suppress(OSError):
                path.unlink()


def account_snapshot(account: str, now: float) -> tuple[float, dict] | None:
    fresh = [entry for entry in _snapshots(account) if now - entry[0] <= QUOTA_USAGE_STALE_SEC]
    return max(fresh, key=lambda entry: entry[0], default=None)


def latest_snapshot(account: str) -> tuple[float, dict] | None:
    return max(_snapshots(account), key=lambda entry: entry[0], default=None)


def _band_path(session_id: str) -> Path:
    return _snapshot_path(session_id).with_suffix(".band")


def forget_bands(session_id: str) -> None:
    """Let the next prompt or tool call tell the quota again, as after a compaction."""
    if session_id:
        _band_path(session_id).unlink(missing_ok=True)


def clear_session_state(session_id: str) -> None:
    if session_id:
        _snapshot_path(session_id).unlink(missing_ok=True)
        forget_bands(session_id)


def _own_reading(session_id: str) -> tuple[float, str, dict[str, Any]] | None:
    data = _stored(_snapshot_path(session_id)) if session_id else {}
    at, limits = data.get("updated_at"), data.get("rate_limits")
    if not isinstance(at, (int, float)) or not isinstance(limits, dict):
        return None
    if time.time() - at > QUOTA_USAGE_STALE_SEC:
        return None
    return float(at), str(data.get("account") or ""), cast("dict[str, Any]", limits)


def _load_native(session_id: str) -> dict | None:
    own = _own_reading(session_id)
    if own is None:
        return None
    probed = _router_reading()
    return probed[2] if probed and probed[1] == own[1] and probed[0] > own[0] else own[2]


def live_reading(session_id: str) -> tuple[float, str, dict[str, Any]] | None:
    """When, for which account and with which windows this session's quota was last measured, by its own model answers
    or by a newer probe of the same account."""
    own, probed = _own_reading(session_id), _router_reading()
    if own is None or (probed and probed[1] == own[1] and probed[0] > own[0]):
        return probed
    return own


def _router_reading() -> tuple[float, str, dict[str, Any]] | None:
    accounts = [name for name, value in os.environ.items() if name.startswith("AH_CC_TOKEN_") and value]
    if len(accounts) != 1:
        return None
    modes = _stored(AGENTIHOOKS_HOME / "claude-router-cache.json").get("modes")
    found = list[tuple[float, dict[str, Any]]]()
    for mode in cast("dict[str, Any]", modes if isinstance(modes, dict) else {}).values():
        entry = ((mode or {}).get("accounts") or {}).get(accounts[0])
        if isinstance(entry, dict) and isinstance(entry.get("observed_at"), (int, float)):
            result = cast("dict[str, Any]", entry.get("result") or {})
            if result.get("provider_status") != "rejected":
                found.append((float(entry["observed_at"]), result))
    at, result = max(found, key=lambda seen: seen[0], default=(0.0, dict[str, Any]()))
    if time.time() - at > QUOTA_USAGE_STALE_SEC:
        return None
    windows = {name: result.get(name) or {} for name in ("five_hour", "seven_day")}
    limits: dict[str, Any] = {
        name: {"used_percentage": window.get("used"), "resets_at": window.get("resets_at")}
        for name, window in windows.items()
    }
    return at, accounts[0].removeprefix("AH_CC_TOKEN_"), limits


def _reset_text(epoch: object) -> str:
    if not isinstance(epoch, (int, float)):
        return "reset unknown"
    seconds = max(0, int(epoch - time.time()))
    if seconds < 3600:
        return f"resets in {seconds // 60}m"
    if seconds < 86400:
        hours, remainder = divmod(seconds // 60, 60)
        return f"resets in {hours}h{remainder:02d}m"
    return f"resets {datetime.fromtimestamp(epoch, tz=timezone.utc).strftime('%a %H:%M UTC')}"


def _window_line(label: str, window: object) -> str | None:
    if not isinstance(window, dict) or not isinstance(window.get("used_percentage"), (int, float)):
        return None
    used = max(0.0, min(100.0, float(window["used_percentage"])))
    return f"{label} REMAINING: {100.0 - used:.0f}% | {_reset_text(window.get('resets_at'))}"


def quota_banner(session_id: str, *, limits: Mapping[str, Any] | None = None) -> str | None:
    if limits is None:
        reading = live_reading(session_id)
        if reading is None:
            return None
        limits = reading[2]
    week = _window_line("7D", limits.get("seven_day"))
    return f"{BANNER_TITLE}\n{week}" if week else None


def band(pct: float) -> int:
    return sum(pct < boundary for boundary in (50, 25, 10, 5))


def _bands(limits: Mapping[str, Any]) -> dict[str, int]:
    used = (limits.get("seven_day") or {}).get("used_percentage")
    if not isinstance(used, (int, float)):
        return {}
    return {"seven_day": band(100.0 - used)}


def _new_band(session_id: str, bands: Mapping[str, int], *, force: bool = False, tool_call: bool = True) -> bool:
    minimum = max(0, int(os.environ.get("QUOTA_USAGE_TOOL_CALLS", "0")))
    path = _band_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        told = _stored(path)
        calls = int(told.get("_calls_since_banner", 0)) + int(tool_call)
        changed = any(told.get(name) != value for name, value in bands.items())
        show = force or (changed and (not told or calls >= minimum))
        if not show and not minimum:
            return False
        state = {**told, **bands} if show else told
        state["_calls_since_banner"] = 0 if show else min(calls, minimum)
        handle.truncate(0)
        handle.write(json.dumps(state))
    return show


def quota_banner_if_changed(session_id: str, *, force: bool = False, tool_call: bool = True) -> str | None:
    reading = live_reading(session_id) if session_id else None
    banner = quota_banner(session_id, limits=reading[2]) if reading else None
    if (
        reading is None
        or banner is None
        or not _new_band(session_id, _bands(reading[2]), force=force, tool_call=tool_call)
    ):
        return None
    return banner


def banner_on_change(session_id: str) -> str | None:
    return quota_banner_if_changed(session_id)


def _transcript_limit(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            start = max(0, stream.tell() - 262144)
            stream.seek(start)
            lines = stream.read().decode("utf-8", errors="replace").splitlines()[1 if start else 0 :]
    except OSError:
        return None
    latest = dict[str, Any]()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError as error:
            logging.getLogger(__name__).warning("quota_usage: malformed transcript line: %s", error)
            continue
        if isinstance(event, dict):
            current = cast("dict[str, Any]", event)
            if current.get("type") == "assistant":
                latest = current
    params = cast("dict[str, Any]", latest.get("apiErrorParams") or {})
    if (
        latest.get("isApiErrorMessage")
        and latest.get("apiErrorStatus") == 429
        and params.get("limit_kind") == "model"
        and str(params.get("limit_model", "")).lower() == "fable"
    ):
        return latest
    return None


def _refused_at(event: dict[str, Any]) -> float | None:
    try:
        return datetime.fromisoformat(str(event.get("timestamp", "")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def fable_reading(account: str) -> tuple[float, float] | None:
    """When a probe last measured the account's Fable week, and the percent used; None while a refusal stands."""
    modes = _stored(AGENTIHOOKS_HOME / "claude-router-cache.json").get("modes")
    fable = cast("dict[str, Any]", modes if isinstance(modes, dict) else {}).get("fable") or {}
    entry = (fable.get("accounts") or {}).get(f"AH_CC_TOKEN_{account}") or {}
    result = entry.get("result") or {}
    used = (result.get("fable") or {}).get("used")
    if result.get("provider_status") == "rejected" or not isinstance(used, (int, float)):
        return None
    return float(entry.get("observed_at") or 0), float(used)


def _fable_has_room(account: str, refused_at: float | None) -> bool:
    """Whether a probe after the refusal found room for Fable, as after a refresh that keeps the reset date."""
    reading = fable_reading(account)
    return refused_at is not None and reading is not None and reading[0] > refused_at and reading[1] < 100


def _refusal_marker(session_id: str) -> Path:
    return _snapshot_path(session_id).with_suffix(".fable-refusal")


def _model_limit_report(
    session_id: str, account: str, reset: int | None, reason: str, environ: Mapping[str, str]
) -> None:
    from scripts.claude_quota_balancer import record_model_refusal
    from scripts.inbox.store import InboxError, connect
    from scripts.swarm.store_faults import StoreError

    marker = _refusal_marker(session_id)
    identity = f"{account}:{reset}"
    if marker.exists() and marker.read_text() == identity:
        return
    snapshot = cast("tuple[float, dict[str, Any]] | None", latest_snapshot(account))
    record_model_refusal(account, reset, cast("dict[str, Any]", snapshot[1]) if snapshot else {}, environ)
    slug, name = environ.get("AGENTIHOOKS_SWARM"), environ.get("AGENTIHOOKS_AGENT_NAME")
    if slug and name:
        try:
            connect(environ).send(name, f"master@{slug}", reason, fyi=True)
        except (InboxError, StoreError):
            return
    marker.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker.write_text(identity)
    marker.chmod(0o600)


def model_limit_block(payload: dict[str, Any], environ: Mapping[str, str] = os.environ) -> str | None:
    session_id, transcript = payload.get("session_id"), payload.get("transcript_path")
    if not session_id or not transcript:
        return None
    event = _transcript_limit(Path(transcript))
    if event is None:
        return None
    reset = cast("dict[str, Any]", event.get("quotaLimits") or {}).get("resetsAt")
    reset = int(reset) if isinstance(reset, (int, float)) else None
    if reset is not None and reset <= time.time():
        return None
    account = environ.get("AGENTIHOOKS_ROUTE_ACCOUNT") or environment_account(environ)
    if _fable_has_room(account, _refused_at(event)):
        _refusal_marker(session_id).unlink(missing_ok=True)
        return None
    when = datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if reset else "unknown"
    reason = f"account={account} Fable week exhausted; reset {when}; choose another model before retrying"
    _model_limit_report(session_id, account, reset, reason, environ)
    marker = AGENTIHOOKS_HOME / "context_usage" / f"{_snapshot_path(session_id).stem}.model"
    try:
        reported = json.loads(marker.read_text())
        models = cast("list[object]", reported) if isinstance(reported, list) else list[object]()
        if len(models) > 2 and "fable" not in str(models[2]).lower():
            return None
    except FileNotFoundError:
        return reason
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning("quota_usage: unreadable model marker: %s", error)
    return reason


def guard_model_limit(payload: dict[str, Any]) -> None:
    """Block a prompt to a spent Fable week; every ``FABLE_RETRY_S`` one prompt goes through and measures it again."""
    from hooks.context import quota_refresh
    from hooks.hook_manager import BlockAction

    reason = model_limit_block(payload)
    if reason is None:
        return
    refused_at = _refused_at(_transcript_limit(Path(payload.get("transcript_path") or "")) or {})
    if refused_at is None or time.time() - refused_at < FABLE_RETRY_S:
        quota_refresh.told(payload.get("session_id", ""), {"fable": (100, 100)}, refused_at or time.time())
        raise BlockAction(reason)


def model_tool_rewrite(payload: dict[str, Any], environ: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    from scripts.claude_quota_balancer import model_launch_args, requested_model
    from scripts.swarm.effort_range import LANE_ENV

    selected = str((payload.get("tool_input") or {}).get("model") or "")
    if payload.get("tool_name") not in ("Task", "Agent") or not selected:
        return None
    active = os.environ if environ is None else environ
    args = ["--model", selected]
    account = active.get("AGENTIHOOKS_ROUTE_ACCOUNT") or environment_account(active)
    changed = model_launch_args(args, account, {**active, LANE_ENV: ""})
    return {"model": requested_model(changed)} if changed != args else None


def observe_model_limit(session_id: str, account: str, slug: str, name: str) -> str | None:
    from scripts.claude_config import claude_home

    if not session_id or any(
        character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for character in session_id
    ):
        return None
    path = next((claude_home() / "projects").glob(f"*/{session_id}.jsonl"), None)
    if path is None:
        return None
    environ = {
        **os.environ,
        "AGENTIHOOKS_ROUTE_ACCOUNT": account,
        "AGENTIHOOKS_SWARM": slug,
        "AGENTIHOOKS_AGENT_NAME": name,
    }
    return model_limit_block({"session_id": session_id, "transcript_path": str(path)}, environ)
