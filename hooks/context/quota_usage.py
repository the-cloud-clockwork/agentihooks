import json
import logging
import os
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

from hooks.config import AGENTIHOOKS_HOME, QUOTA_USAGE_STALE_SEC, QUOTA_USAGE_TOOL_CALLS
from hooks.context.account_sessions import UNROUTED, environment_account

_TITLE = "ATTENTION TO QOUTA USAGE"


def _snapshot_path(session_id: str) -> Path:
    safe_id = "".join(character if character.isalnum() or character in "-_" else "_" for character in session_id)
    return AGENTIHOOKS_HOME / "quota_usage" / f"{safe_id}.json"


def record_rate_limits(session_id: str, rate_limits: dict[str, Any], environ: Mapping[str, str] = os.environ) -> None:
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
    snapshot = dict[str, Any](updated_at=time.time(), rate_limits=windows)
    account = environ.get("AGENTIHOOKS_ROUTE_ACCOUNT") or environment_account(environ)
    if account != UNROUTED:
        snapshot["account"] = account
    path = _snapshot_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(snapshot), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)


def _snapshots(account: str) -> list[tuple[float, dict]]:
    found = []
    for path in (AGENTIHOOKS_HOME / "quota_usage").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            updated = float(data["updated_at"])
            if data.get("account") == account and isinstance(data.get("rate_limits"), dict):
                found.append((updated, data["rate_limits"]))
        except (OSError, ValueError, TypeError, KeyError) as error:
            logging.getLogger(__name__).warning("quota_usage: unreadable snapshot %s: %s", path, error)
            continue
    return found


def account_snapshot(account: str, now: float) -> tuple[float, dict] | None:
    fresh = [entry for entry in _snapshots(account) if now - entry[0] <= QUOTA_USAGE_STALE_SEC]
    return max(fresh, key=lambda entry: entry[0], default=None)


def latest_snapshot(account: str) -> tuple[float, dict] | None:
    return max(_snapshots(account), key=lambda entry: entry[0], default=None)


def clear_session_state(session_id: str) -> None:
    if session_id:
        _snapshot_path(session_id).unlink(missing_ok=True)


def _load_native(session_id: str) -> dict | None:
    if not session_id:
        return None
    try:
        data = json.loads(_snapshot_path(session_id).read_text(encoding="utf-8"))
        if time.time() - float(data["updated_at"]) > QUOTA_USAGE_STALE_SEC:
            return None
        rate_limits = data.get("rate_limits")
        return rate_limits if isinstance(rate_limits, dict) else None
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _load_router_cache() -> dict | None:
    accounts = [name for name, value in os.environ.items() if name.startswith("AH_CC_TOKEN_") and value]
    if len(accounts) != 1:
        return None
    try:
        data = json.loads((AGENTIHOOKS_HOME / "claude-router-cache.json").read_text(encoding="utf-8"))
        modes = data.get("modes") or {}
        for mode in ("fable", "normal"):
            entry = ((modes.get(mode) or {}).get("accounts") or {}).get(accounts[0])
            if not isinstance(entry, dict) or time.time() - float(entry["observed_at"]) > QUOTA_USAGE_STALE_SEC:
                continue
            result = entry.get("result") or {}
            return {
                "five_hour": {
                    "used_percentage": (result.get("five_hour") or {}).get("used"),
                    "resets_at": (result.get("five_hour") or {}).get("resets_at"),
                },
                "seven_day": {
                    "used_percentage": (result.get("seven_day") or {}).get("used"),
                    "resets_at": (result.get("seven_day") or {}).get("resets_at"),
                },
            }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return None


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


def quota_banner(session_id: str) -> str | None:
    rate_limits = _load_native(session_id) or _load_router_cache()
    if not rate_limits:
        return None
    lines = [
        line
        for line in (
            _window_line("5H", rate_limits.get("five_hour")),
            _window_line("7D", rate_limits.get("seven_day")),
        )
        if line
    ]
    if len(lines) != 2:
        return None
    lines.append(f"Shown every {QUOTA_USAGE_TOOL_CALLS} tool calls")
    width = 78
    border = "═" * width
    title = f"║  {_TITLE}".ljust(width + 1) + "║"
    body = "\n".join((f"║  {line}".ljust(width + 1) + "║") for line in lines)
    return f"╔{border}╗\n{title}\n╠{border}╣\n{body}\n╚{border}╝"


def _transcript_limit(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 262144))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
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


def _model_limit_report(
    session_id: str, account: str, reset: int | None, reason: str, environ: Mapping[str, str]
) -> None:
    from redis import RedisError

    from scripts.claude_quota_balancer import record_model_refusal
    from scripts.inbox.store import InboxError, connect

    marker = _snapshot_path(session_id).with_suffix(".fable-refusal")
    identity = f"{account}:{reset}"
    if marker.exists() and marker.read_text() == identity:
        return
    snapshot = cast("tuple[float, dict[str, Any]] | None", latest_snapshot(account))
    record_model_refusal(account, reset, cast("dict[str, Any]", snapshot[1]) if snapshot else {}, environ)
    slug, name = environ.get("AGENTIHOOKS_SWARM"), environ.get("AGENTIHOOKS_AGENT_NAME")
    if slug and name:
        try:
            connect(environ).send(name, f"master@{slug}", reason, fyi=True)
        except (InboxError, RedisError):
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
    when = datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if reset else "unknown"
    reason = f"account={account} Fable week exhausted; reset {when}; choose another model before retrying"
    _model_limit_report(session_id, account, reset, reason, environ)
    marker = AGENTIHOOKS_HOME / "context_usage" / f"{_snapshot_path(session_id).stem}.model"
    try:
        reported = json.loads(marker.read_text())
        models = cast("list[object]", reported) if isinstance(reported, list) else list[object]()
        if len(models) > 2 and "fable" not in str(models[2]).lower():
            return None
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning("quota_usage: unreadable model-limit marker: %s", error)
    return reason


def guard_model_limit(payload: dict[str, Any]) -> None:
    from hooks.hook_manager import BlockAction

    if reason := model_limit_block(payload):
        raise BlockAction(reason)


def model_tool_rewrite(payload: dict[str, Any], environ: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    from scripts.claude_quota_balancer import model_launch_args, requested_model

    selected = str((payload.get("tool_input") or {}).get("model") or "")
    if payload.get("tool_name") not in ("Task", "Agent") or not selected:
        return None
    active = os.environ if environ is None else environ
    args = ["--model", selected]
    account = active.get("AGENTIHOOKS_ROUTE_ACCOUNT") or environment_account(active)
    changed = model_launch_args(args, account, active)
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
