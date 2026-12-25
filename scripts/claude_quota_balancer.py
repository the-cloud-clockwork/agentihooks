#!/usr/bin/env python3

import argparse
import contextlib
import errno
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import KW_ONLY, dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO, cast

from hooks.context.account_sessions import API_ACCOUNT
from scripts import operator_env, session_bands
from scripts.claude_config import claude_home
from scripts.routing import claude_api, envs, place
from scripts.routing.envs import subscription_child
from scripts.routing.slots import API, API_UNBOUNDED, INTERACTIVE, SUBSCRIPTION, Slot, account_key

if TYPE_CHECKING:
    from scripts.routing.master_account import MasterAccount
    from scripts.routing.reservation import SlotGate

TOKEN_PREFIX = "AH_CC_TOKEN_"
HARNESS = "claude"
OAUTH_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
MAX_PROBE_WORKERS = 3
CACHE_TTL_SECONDS = 60
UNREAD = "Fable reading"
OPEN = "OPEN"
NOT_APPLICABLE = "n/a"
MASTERS_ONLY = "MASTERS"
REVOKED = "revoked"
REVOKED_ERROR = "the provider revoked or rejects this token"
AUTH_REJECTED = frozenset({401})
AUTH_FAILED = "authentication_failed"


@dataclass(frozen=True)
class Credential:
    env_name: str
    token: str = field(repr=False)

    @property
    def account(self) -> str:
        return self.env_name.removeprefix(TOKEN_PREFIX)


@dataclass(frozen=True)
class QuotaWindow:
    used: float | None = None
    resets_at: int | None = None

    @property
    def remaining(self) -> float | None:
        if self.used is None:
            return None
        return max(0.0, 100.0 - self.used)


@dataclass(frozen=True)
class ProbeResult:
    account: str
    provider_status: str
    state: str
    margin: float | None
    five_hour: QuotaWindow
    seven_day: QuotaWindow
    fable: QuotaWindow = field(default_factory=QuotaWindow)
    model: str = "?"
    context_used: int | None = None
    context_capacity: int | None = None
    latency_ms: int | None = None
    error: str = ""

    @property
    def routing_left(self) -> float | None:
        return self.margin


@dataclass(frozen=True)
class SessionAccount:
    account: str
    method: str


@dataclass(frozen=True)
class RouteDecision:
    credential: Credential | None
    result: ProbeResult | None
    source: str
    sessions: int | None = None
    max_sessions: int | None = None
    _: KW_ONLY
    kind: str = SUBSCRIPTION

    @property
    def account(self) -> str:
        return API_ACCOUNT if self.kind == API else cast("Credential", self.credential).account


@dataclass(frozen=True)
class RowMarks:
    current: str = ""
    master: "MasterAccount | None" = None
    reserved: str = ""


class RoutingError(RuntimeError):
    def __init__(self, message: str, results: list[ProbeResult] | None = None) -> None:
        super().__init__(message)
        self.results = results or []


def discover_credentials(environ: Mapping[str, str]) -> list[Credential]:
    names = [
        name
        for name in environ
        if name.startswith(TOKEN_PREFIX) and name.removeprefix(TOKEN_PREFIX) not in ("", API_ACCOUNT) and environ[name]
    ]
    return [Credential(name, environ[name]) for name in operator_env.distinct(environ, names)]


def credential_for_slug(credentials: list[Credential], slug: str) -> Credential:
    """The credential for a slug, read with - as _ so a controller Secret key finds the hive's token slot."""
    target = f"{TOKEN_PREFIX}{slug.replace('-', '_')}"
    for credential in credentials:
        if credential.env_name == target:
            return credential
    available = ", ".join(credential.account for credential in credentials) or "none"
    raise RoutingError(f"account suffix '{slug}' not found; available: {available}")


def ancestor_oauth_token(pid: int | None = None) -> str:
    current = os.getppid() if pid is None else pid
    while current > 1:
        proc = Path("/proc") / str(current)
        with contextlib.suppress(OSError):
            for item in (proc / "environ").read_bytes().split(b"\0"):
                name, _, value = item.partition(b"=")
                if name == OAUTH_ENV.encode() and value:
                    return value.decode()
        try:
            current = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return ""
    return ""


def identify_session_account(
    session_env: Mapping[str, str],
    credentials: list[Credential],
    ancestor_token: str = "",
) -> SessionAccount:
    token = session_env.get(OAUTH_ENV) or ancestor_token
    if token:
        for credential in credentials:
            if credential.token == token:
                return SessionAccount(credential.account, "oauth-token")
        return SessionAccount("", "oauth-token-unmatched")
    present = discover_credentials(session_env)
    if len(present) == 1:
        return SessionAccount(present[0].account, "sole-token")
    return SessionAccount("", "unrouted")


def cached_observations(
    *,
    include_fable: bool = False,
    environ: Mapping[str, str] | None = None,
    cache_file: Path | None = None,
) -> list[tuple[float, ProbeResult]]:
    path = cache_file or _cache_path(os.environ if environ is None else environ)
    with _cache_lock(path):
        cache = _read_cache(path)
    modes = cast("dict[str, Any]", cache.get("modes") if isinstance(cache.get("modes"), dict) else {})
    mode_data = modes.get("fable" if include_fable else "normal")
    entries = cast(
        "dict[str, Any] | None",
        cast("dict[str, Any]", mode_data).get("accounts") if isinstance(mode_data, dict) else None,
    )
    observations: list[tuple[float, ProbeResult]] = []
    for entry in (entries or {}).values():
        result = _result_from_data(cast("dict[str, Any]", entry).get("result")) if isinstance(entry, dict) else None
        if result is not None and isinstance(cast("dict[str, Any]", entry).get("observed_at"), (int, float)):
            observations.append((float(cast("dict[str, Any]", entry)["observed_at"]), result))
    return observations


def _cache_path(environ: Mapping[str, str]) -> Path:
    root = Path(environ.get("AGENTIHOOKS_HOME", str(Path.home() / ".agentihooks")))
    return root / "claude-router-cache.json"


def _window_data(window: QuotaWindow) -> dict[str, Any]:
    return {"used": window.used, "resets_at": window.resets_at}


def _window_from_data(data: object) -> QuotaWindow:
    if not isinstance(data, dict):
        return QuotaWindow()
    used = cast("dict[str, Any]", data).get("used")
    resets_at = cast("dict[str, Any]", data).get("resets_at")
    return QuotaWindow(
        used=float(used) if isinstance(used, (int, float)) else None,
        resets_at=int(resets_at) if isinstance(resets_at, (int, float)) else None,
    )


def _result_data(result: ProbeResult) -> dict[str, Any]:
    return {
        "account": result.account,
        "provider_status": result.provider_status,
        "state": result.state,
        "margin": result.margin,
        "five_hour": _window_data(result.five_hour),
        "seven_day": _window_data(result.seven_day),
        "fable": _window_data(result.fable),
        "model": result.model,
        "context_used": result.context_used,
        "context_capacity": result.context_capacity,
        "latency_ms": result.latency_ms,
    }


def _result_from_data(data: object) -> ProbeResult | None:
    if not isinstance(data, dict) or not isinstance(cast("dict[str, Any]", data).get("account"), str):
        return None
    data = cast("dict[str, Any]", data)
    margin = data.get("margin")
    return ProbeResult(
        account=data["account"],
        provider_status=str(data.get("provider_status") or "unknown"),
        state=str(data.get("state") or "UNKNOWN"),
        margin=float(margin) if isinstance(margin, (int, float)) else None,
        five_hour=_window_from_data(data.get("five_hour")),
        seven_day=_window_from_data(data.get("seven_day")),
        fable=_window_from_data(data.get("fable")),
        model=str(data.get("model") or "?"),
        context_used=int(data["context_used"]) if isinstance(data.get("context_used"), (int, float)) else None,
        context_capacity=(
            int(data["context_capacity"]) if isinstance(data.get("context_capacity"), (int, float)) else None
        ),
        latency_ms=int(data["latency_ms"]) if isinstance(data.get("latency_ms"), (int, float)) else None,
    )


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return (
            cast("dict[str, Any]", data)
            if isinstance(data, dict) and cast("dict[str, Any]", data).get("version") == 1
            else {"version": 1, "modes": {}}
        )
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "modes": {}}


def _write_cache(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary_name)
        raise


def _open_cache_lock(path: Path) -> TextIO | None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.with_suffix(path.suffix + ".lock").open("a+", encoding="utf-8")
    except OSError as error:
        if error.errno != errno.EROFS:
            raise
        return None


@contextlib.contextmanager
def _cache_lock(path: Path) -> Generator[bool]:
    handle = _open_cache_lock(path)
    if handle is None:
        yield False
        return
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _probe_command(model: str, claude_bin: str = "claude", include_partial: bool = False) -> list[str]:
    command = [
        claude_bin,
        "-p",
        "Reply with exactly OK.",
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--safe-mode",
        "--no-session-persistence",
        "--permission-prompts",
        "none",
        "--tools",
        "",
        "--system-prompt",
        "Reply with exactly OK.",
        "--max-budget-usd",
        "0.25" if model == "fable" else "0.10",
    ]
    if include_partial:
        command.append("--include-partial-messages")
    return command


def _child_environment(credential: Credential, environ: Mapping[str, str]) -> dict[str, str]:
    child = {name: value for name, value in subscription_child(environ).items() if not name.startswith(TOKEN_PREFIX)}
    child["CLAUDE_CODE_OAUTH_TOKEN"] = credential.token
    return child


def _window(info: dict[str, Any], name: str) -> QuotaWindow:
    raw = cast("dict[str, Any]", cast("dict[str, Any]", info.get("unifiedWindows") or {}).get(name) or {})
    utilization = raw.get("utilization")
    reset = raw.get("resetsAt")
    return QuotaWindow(
        used=float(utilization) * 100 if isinstance(utilization, (int, float)) else None,
        resets_at=int(reset) if isinstance(reset, (int, float)) else None,
    )


def _state(
    provider_status: str,
    five_hour: QuotaWindow,
    seven_day: QuotaWindow,
    fable: QuotaWindow | None = None,
) -> tuple[str, float | None]:
    if provider_status == "rejected":
        return "BLOCKED", 0.0
    reported = [five_hour] if five_hour.used is not None else []
    windows = [*reported, seven_day, *([fable] if fable is not None else [])]
    usages = [window.used for window in windows if window.used is not None]
    if len(usages) != len(windows):
        return "UNKNOWN", None
    highest = max(usages)
    margin = max(0.0, 100.0 - highest)
    if highest >= 90:
        return "DRAIN", margin
    if highest >= 80:
        return "DRAIN_SOON", margin
    if highest >= 65:
        return "REDUCE", margin
    return "NORMAL", margin


def parse_probe(account: str, output: str, elapsed_ms: int, include_fable: bool = False) -> ProbeResult:
    rate_info: dict[str, Any] = {}
    model = "?"
    usage: dict[str, Any] = {}
    model_usage: dict[str, Any] = {}

    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event = cast("dict[str, Any]", event)
        if event.get("type") == "rate_limit_event" and isinstance(event.get("rate_limit_info"), dict):
            rate_info = event["rate_limit_info"]
        elif event.get("type") == "system" and event.get("subtype") == "init":
            model = event.get("model") or model
        elif event.get("type") == "assistant" and isinstance(event.get("message"), dict):
            message = event["message"]
            model = message.get("model") or model
            if isinstance(message.get("usage"), dict):
                usage = message["usage"]
        elif event.get("type") == "result":
            if isinstance(event.get("usage"), dict):
                usage = event["usage"]
            if isinstance(event.get("modelUsage"), dict):
                model_usage = event["modelUsage"]

    five_hour = _window(rate_info, "five_hour")
    seven_day = _window(rate_info, "seven_day")
    fable = _window(rate_info, "seven_day_overage_included")
    provider_status = str(rate_info.get("status") or "unknown")
    state, margin = _state(provider_status, five_hour, seven_day, fable if include_fable else None)
    context_used = None
    if usage:
        context_used = sum(
            int(usage.get(key) or 0)
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
    selected_model_usage = (
        cast("dict[str, Any]", model_usage.get(model)) if isinstance(model_usage.get(model), dict) else None
    )
    if selected_model_usage is None and len(model_usage) == 1:
        selected_model_usage = cast("dict[str, Any]", next(iter(model_usage.values())))
    context_capacity = None
    if isinstance(selected_model_usage, dict) and isinstance(selected_model_usage.get("contextWindow"), (int, float)):
        context_capacity = int(selected_model_usage["contextWindow"])

    return ProbeResult(
        account=account,
        provider_status=provider_status,
        state=state,
        margin=margin,
        five_hour=five_hour,
        seven_day=seven_day,
        fable=fable,
        model=model,
        context_used=context_used,
        context_capacity=context_capacity,
        latency_ms=elapsed_ms,
    )


def probe_credential(
    credential: Credential,
    model: str,
    timeout: float,
    environ: Mapping[str, str],
    include_fable: bool = False,
    claude_bin: str = "claude",
) -> ProbeResult:
    if not include_fable:
        from scripts import claude_usage  # claude_usage imports this module

        try:
            return claude_usage.probe(
                credential.account, credential.token, model, timeout=min(timeout, claude_usage.TIMEOUT_S)
            )
        except claude_usage.Unreachable:
            pass
    started = time.monotonic()
    try:
        completed = subprocess.run(
            _probe_command(model, claude_bin),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_child_environment(credential, environ),
        )
    except FileNotFoundError:
        return _error_result(credential.account, "claude executable not found")
    except subprocess.TimeoutExpired:
        return _error_result(credential.account, f"probe timed out after {timeout:g}s")

    elapsed_ms = round((time.monotonic() - started) * 1000)
    if auth_rejected(completed.stdout):
        return revoked_result(credential.account, elapsed_ms)
    result = parse_probe(credential.account, completed.stdout, elapsed_ms, include_fable)
    if completed.returncode != 0 and not (
        include_fable and result.provider_status == "rejected" and result.fable.used == 100
    ):
        return _error_result(credential.account, f"claude exited {completed.returncode}", elapsed_ms)
    if result.state == "UNKNOWN":
        return ProbeResult(**cast("dict[str, Any]", {**result.__dict__, "error": "rate-limit windows unavailable"}))
    return result


def probe_credentials(
    credentials: list[Credential],
    model: str,
    timeout: float,
    environ: Mapping[str, str],
    include_fable: bool = False,
    claude_bin: str = "claude",
) -> list[ProbeResult]:
    worker = partial(
        probe_credential,
        model=model,
        timeout=timeout,
        environ=environ,
        include_fable=include_fable,
        claude_bin=claude_bin,
    )
    with ThreadPoolExecutor(max_workers=min(MAX_PROBE_WORKERS, len(credentials))) as executor:
        return list(executor.map(worker, credentials))


def _redact(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "<redacted>")
    return redacted


def probe_account_metadata(
    credential: Credential,
    *,
    model: str,
    timeout: float,
    environ: Mapping[str, str],
    claude_bin: str,
    secrets: list[str],
) -> dict[str, Any]:
    command = _probe_command(model, claude_bin, include_partial=True)
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_child_environment(credential, environ),
        )
        stdout = completed.stdout
        stderr = completed.stderr
        return_code = completed.returncode
        error = ""
    except FileNotFoundError:
        stdout, stderr, return_code, error = "", "", None, "claude executable not found"
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        return_code, error = None, f"probe timed out after {timeout:g}s"

    safe_stdout = _redact(stdout, secrets)
    events: list[Any] = []
    non_json: list[str] = []
    for line in safe_stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            non_json.append(line)
    return {
        "account": credential.account,
        "env_var": credential.env_name,
        "probe_model": model,
        "return_code": return_code,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "error": error,
        "events": events,
        "non_json_stdout": non_json,
        "stderr": _redact(stderr, secrets),
        "probe_command": command,
    }


def collect_account_metadata(
    credentials: list[Credential],
    *,
    include_fable: bool = False,
    timeout: float = 60,
    environ: Mapping[str, str] | None = None,
    claude_bin: str = "claude",
) -> dict[str, Any]:
    active_env = os.environ if environ is None else environ
    model = "fable" if include_fable else "haiku"
    secrets = [credential.token for credential in credentials]
    inherited = active_env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    if inherited:
        secrets.append(inherited)
    worker = partial(
        probe_account_metadata,
        model=model,
        timeout=timeout,
        environ=active_env,
        claude_bin=claude_bin,
        secrets=secrets,
    )
    with ThreadPoolExecutor(max_workers=min(MAX_PROBE_WORKERS, len(credentials))) as executor:
        accounts = list(executor.map(worker, credentials))
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "probe_model": model,
        "account_count": len(accounts),
        "accounts": accounts,
    }


def _entry_is_fresh(entry: object, now: float, include_fable: bool) -> bool:
    if not isinstance(entry, dict) or not isinstance(cast("dict[str, Any]", entry).get("observed_at"), (int, float)):
        return False
    if now - float(cast("dict[str, Any]", entry)["observed_at"]) >= CACHE_TTL_SECONDS:
        return False
    result = _result_from_data(cast("dict[str, Any]", entry).get("result"))
    if result is None:
        return False
    windows = [result.five_hour, result.seven_day, *([result.fable] if include_fable else [])]
    return all(window.resets_at is None or window.resets_at > now for window in windows)


def _current_tokens(environ: Mapping[str, str]) -> set[str]:
    filled = dict(environ)
    if not operator_env.files(filled):
        return set()
    operator_env.fill(filled)
    return {credential.env_name for credential in discover_credentials(filled)}


def _drop_tokenless(modes: dict[str, Any], probed: set[str], current: set[str]) -> None:
    if not current:
        return
    for data in modes.values():
        if isinstance(data, dict) and isinstance(cast("dict[str, Any]", data).get("accounts"), dict):
            data["accounts"] = {
                name: entry
                for name, entry in cast("dict[str, Any]", data["accounts"]).items()
                if name in probed | current
            }


def collect_results(
    credentials: list[Credential],
    *,
    include_fable: bool = False,
    refresh: bool = False,
    timeout: float = 60,
    environ: Mapping[str, str] | None = None,
    cache_file: Path | None = None,
    claude_bin: str = "claude",
    now: float | None = None,
) -> tuple[list[ProbeResult], str]:
    active_env = os.environ if environ is None else environ
    path = cache_file or _cache_path(active_env)
    timestamp = time.time() if now is None else now
    mode = "fable" if include_fable else "normal"
    probe_model = "fable" if include_fable else "haiku"

    with _cache_lock(path) as locked:
        cache = _read_cache(path)
        modes = cache.setdefault("modes", {})
        mode_data = cast("dict[str, Any]", modes.get(mode)) if isinstance(modes.get(mode), dict) else {}
        entries = (
            cast("dict[str, Any]", mode_data.get("accounts")) if isinstance(mode_data.get("accounts"), dict) else {}
        )
        cached: dict[str, ProbeResult] = {}
        missing: list[Credential] = []

        for credential in credentials:
            entry = entries.get(credential.env_name)
            result = _result_from_data(cast("dict[str, Any]", entry).get("result")) if isinstance(entry, dict) else None
            if not refresh and result is not None and _entry_is_fresh(cast("object", entry), timestamp, include_fable):
                cached[credential.env_name] = result
            else:
                missing.append(credential)

        live = (
            probe_credentials(
                missing,
                probe_model,
                timeout,
                active_env,
                include_fable,
                claude_bin,
            )
            if missing
            else []
        )
        live_by_name = {credential.env_name: result for credential, result in zip(missing, live, strict=True)}
        probed = {credential.env_name for credential in credentials}
        new_entries = {name: entry for name, entry in entries.items() if name not in probed}
        for credential in credentials:
            result = live_by_name.get(credential.env_name) or cached.get(credential.env_name)
            if result is not None and result.state not in {"ERROR", "UNKNOWN"}:
                observed_at = (
                    timestamp if credential.env_name in live_by_name else entries[credential.env_name]["observed_at"]
                )
                new_entries[credential.env_name] = {"observed_at": observed_at, "result": _result_data(result)}
        modes[mode] = {"accounts": new_entries}
        _drop_tokenless(modes, probed, _current_tokens(active_env))
        if locked:
            with contextlib.suppress(OSError):
                _write_cache(path, cache)

    ordered = [live_by_name.get(credential.env_name) or cached.get(credential.env_name) for credential in credentials]
    return [result for result in ordered if result is not None], "live" if missing else "cached"


def _error_result(account: str, error: str, latency_ms: int | None = None) -> ProbeResult:
    return ProbeResult(
        account=account,
        provider_status="error",
        state="ERROR",
        margin=None,
        five_hour=QuotaWindow(),
        seven_day=QuotaWindow(),
        latency_ms=latency_ms,
        error=error,
    )


def revoked_result(account: str, latency_ms: int | None) -> ProbeResult:
    return ProbeResult(
        account=account,
        provider_status=REVOKED,
        state="REVOKED",
        margin=0.0,
        five_hour=QuotaWindow(),
        seven_day=QuotaWindow(),
        latency_ms=latency_ms,
        error=REVOKED_ERROR,
    )


def auth_rejected(output: str) -> bool:
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and (
            cast("dict[str, Any]", event).get("api_error_status") in AUTH_REJECTED
            or cast("dict[str, Any]", event).get("error") == AUTH_FAILED
        ):
            return True
    return False


def _metric(value: float | None) -> float:
    return -1.0 if value is None else value


def refused(result: ProbeResult) -> bool:
    return result.provider_status in ("rejected", REVOKED)


def account_cap(
    result: ProbeResult,
    now: float | None = None,
    include_fable: bool = False,
    environ: Mapping[str, str] | None = None,
) -> int | None:
    """Live sessions the account may hold under the session bands, or the swarm worker cap under ``environ``; None
    without a full reading."""
    if refused(result):
        return 0
    timestamp = time.time() if now is None else now
    weeks = [result.seven_day, *([result.fable] if include_fable else [])]
    left = [session_bands.left(window.used, window.resets_at, timestamp) for window in weeks]
    five = session_bands.left(result.five_hour.used, result.five_hour.resets_at, timestamp)
    week = None if None in left else min(value for value in left if value is not None)
    from scripts.routing import reservation

    if reservation.primary_reserved(result.account, week, os.environ):
        return 0
    return session_bands.cap(five, week) if environ is None else session_bands.worker_cap(five, week, environ)


def is_routable(result: ProbeResult, now: float | None = None, include_fable: bool = False) -> bool:
    return bool(account_cap(result, now, include_fable))


def _spend_by(result: ProbeResult, now: float) -> float | None:
    five = session_bands.left(result.five_hour.used, result.five_hour.resets_at, now)
    return session_bands.spend_by(five, session_bands.upcoming(result.seven_day.resets_at, now))


def rank_results(results: list[ProbeResult], include_fable: bool = False) -> list[ProbeResult]:
    return sorted(
        results,
        key=lambda result: (
            result.margin is None,
            -_metric(result.margin),
            -_metric(result.fable.remaining) if include_fable else 0,
            -_metric(result.seven_day.remaining),
            -_metric(result.five_hour.remaining),
            result.account,
        ),
    )


@dataclass(frozen=True)
class ClaudeTokenSource:
    options: Mapping[str, Any] = field(default_factory=cast("Callable[[], dict[str, Any]]", dict))
    sessions: Mapping[str, int] = field(default_factory=cast("Callable[[], dict[str, int]]", dict))
    exclude: frozenset[str] = frozenset()
    gate: "SlotGate | None" = None

    def results(self, environ: Mapping[str, str], now: float | None = None) -> tuple[list[ProbeResult], str]:
        credentials = discover_credentials(environ)
        if not credentials:
            return [], "cached"
        timing = {} if now is None else {"now": now}
        return collect_results(
            credentials, **cast("dict[str, Any]", self.options), environ=environ, **cast("dict[str, Any]", timing)
        )

    def cap(self, result: ProbeResult, now: float, environ: Mapping[str, str] | None = None) -> int | None:
        week_left = session_bands.left(result.seven_day.used, result.seven_day.resets_at, now)
        if self.gate is not None and self.gate.closes(result.account, week_left):
            return 0
        return account_cap(result, now, bool(self.options.get("include_fable")), environ)

    def offer(self, results: list[ProbeResult], now: float) -> list[Slot]:
        return [
            Slot(HARNESS, result.account, cap, self.sessions.get(result.account, 0), _spend_by(result, now))
            for result in results
            if result.account not in self.exclude and (cap := self.cap(result, now)) is not None
        ]

    def slots(self, environ: Mapping[str, str], now: float) -> list[Slot]:
        results, _ = self.results(environ, now)
        return self.offer(results, now)

    def child_env(self, slot: Slot, environ: Mapping[str, str]) -> dict[str, str]:
        return _child_environment(credential_for_slug(discover_credentials(environ), slot.account), environ)


def select_credential(
    environ: Mapping[str, str] | None = None,
    *,
    include_fable: bool = False,
    refresh: bool = False,
    timeout: float = 60,
    cache_file: Path | None = None,
    claude_bin: str = "claude",
    sessions: Mapping[str, int] | None = None,
    exclude: Iterable[str] = (),
    now: float | None = None,
) -> RouteDecision:
    """Split launches between the api and the token pool by weight, then take the free seat with the fewest sessions."""
    active_env = os.environ if environ is None else environ
    credentials = discover_credentials(active_env)
    excluded = set(exclude)
    live = sessions or {}
    timestamp = time.time() if now is None else now
    api, weight = _api_side(active_env, live, excluded, timestamp)
    if not credentials and not api:
        raise RoutingError(
            "; ".join([f"no non-empty {TOKEN_PREFIX}* variables found", *_closed(active_env, live, timestamp)])
        )
    options = {
        "include_fable": include_fable,
        "refresh": refresh,
        "timeout": timeout,
        "cache_file": cache_file,
        "claude_bin": claude_bin,
    }
    from scripts.routing import reservation

    gate = None if reservation.is_master_session(active_env) else reservation.slot_gate(HARNESS, active_env)
    tokens = ClaudeTokenSource(options, live, frozenset(excluded), gate)
    results, source = tokens.results(active_env)
    seats = tokens.offer(results, timestamp)
    reserve = {
        slug.strip() for slug in active_env.get("AGENTIHOOKS_RESERVE_ACCOUNTS", str()).split(",") if slug.strip()
    }
    pool_live = sum(live.get(credential.account, 0) for credential in credentials)
    seat = place.place(api, seats, weight, pool_live)
    if seat is not None and seat.kind != API and seat.account in reserve:
        seat = session_bands.pick(other for other in seats if other.account not in reserve) or seat
    if seat is None:
        outside = f" outside {', '.join(sorted(excluded))}" if excluded else ""
        no_seat = f"no Claude account has a free session under its quota band{outside}"
        raise RoutingError("; ".join([no_seat, *_closed(active_env, live, timestamp)]), results)
    if seat.kind == API:
        return RouteDecision(None, None, source, seat.sessions, seat.cap, kind=API)
    by_account = {credential.account: credential for credential in credentials}
    by_result = {result.account: result for result in results}
    return RouteDecision(
        by_account[seat.account], by_result[seat.account], source, sessions=seat.sessions, max_sessions=seat.cap
    )


def select_master_credential(environ: Mapping[str, str], **options: Any) -> RouteDecision:
    """The master takes a free seat, else the open account with the most room even when lane agents fill its cap."""
    try:
        return select_credential(environ, **options)
    except RoutingError as exc:
        timestamp = time.time() if options.get("now") is None else options["now"]
        excluded = set(options.get("exclude", ()))
        reserve = {slug.strip() for slug in environ.get("AGENTIHOOKS_RESERVE_ACCOUNTS", "").split(",")}
        fable = cast("bool", options.get("include_fable"))
        open_results = [
            result for result in exc.results if result.account not in excluded and is_routable(result, timestamp, fable)
        ]
        if not open_results:
            raise
        best = rank_results([result for result in open_results if result.account not in reserve] or open_results, fable)
        return RouteDecision(
            credential_for_slug(discover_credentials(environ), best[0].account), best[0], "master overflow"
        )


def forced_credential(environ: Mapping[str, str], refused: RoutingError, exclude: Iterable[str]) -> RouteDecision:
    """The account with the most room among the probes a master selection ``refused``, even under every quota floor,
    for a forced master start; ``refused`` again when every probed account is excluded."""
    excluded = set(exclude)
    found = [result for result in refused.results if result.account not in excluded]
    if not found:
        raise refused
    best = rank_results(found)[0]
    return RouteDecision(credential_for_slug(discover_credentials(environ), best.account), best, "forced master")


def select_launch_credential(
    environ: Mapping[str, str],
    *,
    include_fable: bool = False,
    claude_bin: str = "claude",
    sessions: Mapping[str, int] | None = None,
    exclude: Iterable[str] = (),
    cache_file: Path | None = None,
    now: float | None = None,
) -> RouteDecision:
    """A swarm or hive slot launch keeps the session cap; an operator launch overflows like the master.

    Both also route over the operator's token block, as the shell of a reused herdr pane may never have loaded it;
    a block token replaces the caller's value of the same name, as operator_env.fill renews it for every launcher.
    """
    environ = {**environ, **operator_env.block_tokens()}
    options: dict[str, Any] = {
        "include_fable": include_fable,
        "claude_bin": claude_bin,
        "sessions": sessions,
        "exclude": exclude,
        "cache_file": cache_file,
        "now": now,
    }
    if environ.get("AGENTIHOOKS_SWARM") or environ.get("AGENTIHOOKS_SLOT_HIVE"):
        return select_credential(environ, **options)
    try:
        return select_master_credential(environ, **options)
    except RoutingError as exc:
        if not exc.results:
            raise
        timestamp = time.time() if now is None else now
        reasons = "; ".join(
            f"{result.account}: {_launch_refusal(result, timestamp, include_fable, set(exclude))}"
            for result in exc.results
        )
        raise RoutingError(f"no Claude account is open: {reasons}", exc.results) from exc


def _launch_refusal(result: ProbeResult, now: float, include_fable: bool, excluded: set[str]) -> str:
    """Why an operator launch cannot take this account."""
    if result.account in excluded:
        return "excluded from this launch"
    if refused(result):
        return REVOKED_ERROR
    weeks = [result.seven_day, *([result.fable] if include_fable else [])]
    left = [session_bands.left(window.used, window.resets_at, now) for window in weeks]
    if None in left:
        return "no fresh quota reading"
    week = min(value for value in left if value is not None)
    from scripts.routing import reservation

    if reservation.primary_reserved(result.account, week, os.environ):
        return "the primary login keeps its week reserve"
    if week < session_bands.WEEK_FLOOR:
        return f"{week:.0f}% of its week left, under the {session_bands.WEEK_FLOOR:g}% floor"
    five = session_bands.left(result.five_hour.used, result.five_hour.resets_at, now)
    if five is not None and five < session_bands.HANDOFF_FIVE:
        return f"{five:.0f}% of its five hour window left, under the {session_bands.HANDOFF_FIVE:g}% floor"
    return "open"


def _api_side(
    environ: Mapping[str, str], sessions: Mapping[str, int], excluded: set[str], now: float
) -> tuple[list[Slot], int]:
    if API_ACCOUNT in excluded:
        return [], 0
    return place.api_side(claude_api.ClaudeApiSource(sessions), HARNESS, environ, now)


def _closed(environ: Mapping[str, str], sessions: Mapping[str, int], now: float) -> list[str]:
    return place.closure(claude_api.ClaudeApiSource(sessions), HARNESS, environ, now)


def forced(environ: Mapping[str, str], route: str) -> RouteDecision:
    if route.startswith("named:"):
        reference = route.removeprefix("named:").removeprefix(TOKEN_PREFIX)
        name = f"{TOKEN_PREFIX}{reference}"
        credential = credential_for_slug(
            discover_credentials({key: value for key, value in environ.items() if key == name}), reference
        )
        return _forced_credential(credential, environ)
    if route != API_ACCOUNT:
        return _forced_credential(credential_for_slug(discover_credentials(environ), route), environ)
    if not claude_api.provider(environ):
        raise RoutingError(f"account '{API_ACCOUNT}' needs an api endpoint; none is configured")
    return RouteDecision(None, None, "forced", kind=API)


def _forced_credential(credential: Credential, environ: Mapping[str, str]) -> RouteDecision:
    from scripts.routing import reservation

    worker = environ.get("AGENTIHOOKS_SWARM") or environ.get("AGENTIHOOKS_SLOT_HIVE")
    if worker and not reservation.is_master_session(environ):
        gate = reservation.slot_gate(HARNESS, environ)
        if account_key(credential.account) in gate.accounts:
            results, _ = collect_results([credential], environ=environ)
            now = time.time()
            if any(
                gate.closes(
                    credential.account, session_bands.left(result.seven_day.used, result.seven_day.resets_at, now)
                )
                for result in results
            ):
                raise RoutingError(gate.reason, results)
    return RouteDecision(credential, None, "forced")


def launch_environment(decision: RouteDecision, environ: Mapping[str, str]) -> dict[str, str]:
    if decision.kind == API:
        child = envs.api_child(environ)
    else:
        child = _child_environment(cast("Credential", decision.credential), environ)
        child[cast("Credential", decision.credential).env_name] = cast("Credential", decision.credential).token
    child["AGENTIHOOKS_ROUTE_ACCOUNT"] = decision.account
    return child


def format_selection(decision: RouteDecision, include_fable: bool = False) -> str:
    if decision.kind == API:
        sessions = f"sessions={decision.sessions}/{decision.max_sessions}"
        return f"[agenti] account={API_ACCOUNT} kind={API} {sessions} source={decision.source}"
    result = cast("ProbeResult", decision.result)
    parts = [
        f"account={result.account}",
        f"routing_left={_percent(result.routing_left)}",
        f"5h_left={_percent(result.five_hour.remaining)}",
        f"7d_left={_percent(result.seven_day.remaining)}",
    ]
    if include_fable:
        parts.append(f"fable_left={_percent(result.fable.remaining)}")
    if decision.sessions is not None:
        parts.append(f"sessions={decision.sessions}/{decision.max_sessions}")
    parts.append(f"source={decision.source}")
    return "[agenti] " + " ".join(parts)


def _settings_model(source: str) -> str:
    if not source:
        return ""
    try:
        settings = json.loads(source if source.lstrip().startswith("{") else Path(source).read_text(encoding="utf-8"))
        return str(cast("dict[str, Any]", settings).get("model") or "") if isinstance(settings, dict) else ""
    except (OSError, json.JSONDecodeError):
        return ""


def _before_prompt(args: list[str]) -> tuple[list[str], list[str]]:
    """The flags of a launch, and the rest from the ``--`` after which Claude Code reads only the prompt."""
    end = args.index("--") if "--" in args else len(args)
    return args[:end], args[end:]


def requested_model(
    extra_args: list[str], settings_path: Path | None = None, environ: Mapping[str, str] | None = None
) -> str:
    selected, settings = "", ""
    flags = iter(_before_prompt(extra_args)[0])
    for value in flags:
        if value == "--model":
            selected = next(flags, "")
        elif value.startswith("--model="):
            selected = value.split("=", 1)[1]
        elif value == "--settings":
            settings = next(flags, "")
        elif value.startswith("--settings="):
            settings = value.split("=", 1)[1]
    active = os.environ if environ is None else environ
    return (
        selected
        or active.get("ANTHROPIC_MODEL")
        or _settings_model(settings)
        or _settings_model(str(settings_path or claude_home(active) / "settings.json"))
        or active.get("ANTHROPIC_DEFAULT_MODEL")
        or ""
    )


def route_requires_fable(extra_args: list[str], settings_path: Path | None = None) -> bool:
    return "fable" in requested_model(extra_args, settings_path).lower()


def model_eligibility(
    account: str, model: str, environ: Mapping[str, str], *, now: float | None = None
) -> tuple[bool, str]:
    if account == API_ACCOUNT or "fable" not in model.lower():
        return True, ""
    timestamp = time.time() if now is None else now
    readings = [
        (observed, result)
        for observed, result in cached_observations(include_fable=True, environ=environ)
        if account_key(result.account) == account_key(account)
    ]
    if not readings:
        return False, f"{UNREAD} unknown; reset unknown"
    observed, result = max(readings, key=lambda reading: reading[0])
    reset = result.fable.resets_at
    reset_text = datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if reset else "unknown"
    left = session_bands.left(result.fable.used, reset, timestamp)
    if result.fable.used == 100 and (reset is None or reset > timestamp):
        return False, f"Fable week exhausted; reset {reset_text}"
    if not session_bands.fresh(observed, timestamp):
        return False, f"{UNREAD} stale; reset {reset_text}"
    if result.fable.used is None or left is None:
        return False, f"{UNREAD} unknown; reset {reset_text}"
    reading = replace(result, provider_status="allowed") if result.fable.used == 100 else result
    capacity = account_cap(reading, timestamp, include_fable=True, environ=environ)
    if capacity is None or capacity <= 0:
        return False, f"Fable account has no model capacity; reset {reset_text}"
    return True, ""


def model_launch_args(args: list[str], account: str, environ: Mapping[str, str]) -> list[str]:
    selected = requested_model(args, claude_home(environ) / "settings.json", environ)
    allowed, reason = model_eligibility(account, selected, environ)
    if allowed:
        return args
    from scripts.swarm import default_models, effort_range, expert_launch, store

    if environ.get(effort_range.LANE_ENV) == expert_launch.LANE:
        if reason.startswith(UNREAD):
            return args
        raise RoutingError(f"{expert_launch.NO_FABLE}: {account}: {reason}")
    slug = environ.get("AGENTIHOOKS_SWARM", "")
    try:
        config = cast(Any, store).connect(environ).config(slug) if slug else None
        fallback = default_models.model(config, HARNESS)
    except Exception:
        fallback = default_models.DEFAULTS[HARNESS]
    if not fallback or "fable" in fallback.lower():
        fallback = default_models.DEFAULTS[HARNESS]
    kept = list[str]()
    given, prompt = _before_prompt(args)
    flags = iter(given)
    for flag in flags:
        if flag == "--model":
            next(flags, None)
        elif not flag.startswith("--model="):
            kept.append(flag)
    print(f"[agenti] account={account} {reason}; launching {fallback}", file=sys.stderr, flush=True)
    return [*kept, "--model", fallback, *prompt]


def record_model_refusal(
    account: str, reset: int | None, limits: Mapping[str, Any], environ: Mapping[str, str]
) -> None:
    readings = [
        (observed, result)
        for mode in (False, True)
        for observed, result in cached_observations(include_fable=mode, environ=environ)
        if account_key(result.account) == account_key(account)
    ]
    previous = max(readings, key=lambda reading: reading[0])[1] if readings else None
    windows = list[QuotaWindow]()
    for name in ("five_hour", "seven_day"):
        window = cast("dict[str, Any]", limits.get(name) or {})
        fallback = getattr(previous, name, QuotaWindow())
        windows.append(
            QuotaWindow(window.get("used_percentage", fallback.used), window.get("resets_at", fallback.resets_at))
        )
    result = ProbeResult(
        account, "rejected", "LIMIT", 0, windows[0], windows[1], QuotaWindow(100, reset), model="fable"
    )
    path = _cache_path(environ)
    with _cache_lock(path) as locked:
        if not locked:
            return
        cache = _read_cache(path)
        entries = cache.setdefault("modes", {}).setdefault("fable", {}).setdefault("accounts", {})
        entries[f"{TOKEN_PREFIX}{account}"] = {"observed_at": time.time(), "result": _result_data(result)}
        _write_cache(path, cache)


def _percent(value: float | None) -> str:
    return "?" if value is None else f"{value:.0f}%"


def _duration(seconds: int | None, now: int) -> str:
    if seconds is None:
        return "?"
    return _span(max(0, seconds - now))


def _span(remaining: int) -> str:
    if remaining < 3600:
        return f"{remaining // 60}m"
    if remaining < 86400:
        hours, remainder = divmod(remaining, 3600)
        minutes = remainder // 60
        return f"{hours}h{minutes:02d}m"
    days, remainder = divmod(remaining, 86400)
    hours = remainder // 3600
    return f"{days}d{hours:02d}h"


def _cap_text(cap: int | None) -> str:
    if cap is None:
        return "?"
    return "none" if cap >= API_UNBOUNDED else str(cap)


def _weight_text(weight: float | None) -> str:
    return "-" if weight is None else f"{weight}%"


def _api_line(slot: Slot, include_fable: bool, sessions: Mapping[str, int] | None, observed: bool) -> list[str]:
    return [
        "-",
        f"{slot.account} ({slot.provider})",
        API,
        OPEN,
        *([f"{slot.sessions}/{_cap_text(slot.cap)}"] if sessions is not None else []),
        _weight_text(slot.weight),
        _cap_text(slot.cap),
        *[NOT_APPLICABLE] * (7 if include_fable else 5),
        *(["-"] if observed else []),
    ]


def _account_text(account: str, marks: RowMarks) -> str:
    text = f"{account} (current)" if marks.current and account == marks.current else account
    return f"{text} {marks.master.marker}" if marks.master and marks.master.slug == account else text


def _interactive_line(
    master: "MasterAccount", include_fable: bool, sessions: Mapping[str, int] | None, observed: bool
) -> list[str]:
    return [
        "-",
        f"{master.slug} {master.marker}",
        INTERACTIVE,
        MASTERS_ONLY,
        *([f"{sessions.get(master.slug, 0)}/?"] if sessions is not None else []),
        _weight_text(None),
        "?",
        *[NOT_APPLICABLE] * (7 if include_fable else 5),
        *(["-"] if observed else []),
    ]


def render_table(
    results: list[ProbeResult],
    now: int | None = None,
    include_fable: bool = False,
    observed: Mapping[str, float] | None = None,
    sessions: Mapping[str, int] | None = None,
    api: Sequence[Slot] = (),
    marks: RowMarks = RowMarks(),
) -> str:
    master = marks.master
    timestamp = int(time.time()) if now is None else now
    headers = [
        "#",
        "ACCOUNT",
        "KIND",
        "STATE",
        *(["SESSIONS"] if sessions is not None else []),
        "WEIGHT",
        "CAP",
        "ROUTING LEFT",
        "5H LEFT",
        "5H RESET",
        "7D LEFT",
        "7D RESET",
    ]
    if include_fable:
        headers.extend(["FABLE LEFT", "FABLE RESET"])
    if observed is not None:
        headers.append("AGE")
    rows: list[list[str]] = []
    for rank, result in enumerate(rank_results(results, include_fable), 1):
        cap = _cap_text(account_cap(result, timestamp, include_fable))
        row = [
            str(rank),
            _account_text(result.account, marks),
            SUBSCRIPTION,
            result.state,
            *([f"{sessions.get(result.account, 0)}/{cap}"] if sessions is not None else []),
            _weight_text(None),
            cap,
            _percent(result.margin),
            _percent(result.five_hour.remaining),
            _duration(result.five_hour.resets_at, timestamp),
            _percent(result.seven_day.remaining),
            _duration(result.seven_day.resets_at, timestamp),
        ]
        if include_fable:
            row.extend([_percent(result.fable.remaining), _duration(result.fable.resets_at, timestamp)])
        if observed is not None:
            seen = observed.get(result.account)
            row.append("?" if seen is None else _span(max(0, timestamp - int(seen))))
        rows.append(row)
    rows.extend(_api_line(slot, include_fable, sessions, observed is not None) for slot in api)
    listed = {result.account for result in results}
    interactive = master if master and master.kind == INTERACTIVE and master.slug not in listed else None
    if interactive:
        rows.append(_interactive_line(interactive, include_fable, sessions, observed is not None))
    widths = [max(len(headers[index]), *(len(row[index]) for row in rows)) for index in range(len(headers))]
    lines = ["  ".join(value.ljust(widths[index]) for index, value in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    lines.extend("  ".join(value.ljust(widths[index]) for index, value in enumerate(row)) for row in rows)
    errors = [f"{result.account}: {result.error}" for result in rank_results(results, include_fable) if result.error]
    if errors:
        lines.extend(["", *errors])
    if master and marks.reserved:
        lines.extend(["", f"{master.slug}: {marks.reserved}"])
    known = {result.account for result in results} | {slot.account for slot in api}
    known |= {interactive.slug} if interactive else set()
    unlisted = {account: count for account, count in (sessions or {}).items() if account not in known}
    if unlisted:
        lines.extend(["", *(f"{account}: {count} session(s)" for account, count in sorted(unlisted.items()))])
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rank Claude Code OAuth accounts by remaining routing capacity")
    parser.add_argument("--dry-run", action="store_true", help="probe and rank accounts without launching workload")
    parser.add_argument(
        "--show-account-metadata",
        metavar="SLUG",
        default="",
        help="print every JSON event returned by a fresh probe for AH_CC_TOKEN_<SLUG>",
    )
    parser.add_argument("--fable", action="store_true", help="probe and include the separate Fable weekly quota")
    parser.add_argument("--refresh", action="store_true", help="ignore the 60-second quota cache")
    parser.add_argument("--timeout", type=float, default=60, help="per-account probe timeout in seconds")
    return parser


def main() -> int:
    args = _parser().parse_args()
    if not args.dry_run and not args.show_account_metadata:
        print("claude-quota-balancer: use --dry-run or --show-account-metadata", file=sys.stderr)
        return 2
    started = time.monotonic()
    credentials = discover_credentials(os.environ)
    if not credentials:
        print(f"claude-quota-balancer: no non-empty {TOKEN_PREFIX}* variables found", file=sys.stderr)
        return 2
    if args.show_account_metadata:
        try:
            credential = credential_for_slug(credentials, args.show_account_metadata)
        except RoutingError as exc:
            print(f"claude-quota-balancer: {exc}", file=sys.stderr)
            return 2
        metadata = collect_account_metadata(
            [credential],
            include_fable=args.fable,
            timeout=args.timeout,
        )
        print(json.dumps(metadata, indent=2, sort_keys=True))
        return 0 if all(account["return_code"] == 0 for account in metadata["accounts"]) else 1
    workers = min(MAX_PROBE_WORKERS, len(credentials))
    results, source = collect_results(
        credentials,
        include_fable=args.fable,
        refresh=args.refresh,
        timeout=args.timeout,
    )
    print(render_table(results, include_fable=args.fable))
    print(
        f"\nDry-run execution time: {time.monotonic() - started:.2f}s "
        f"(accounts={len(credentials)}, max_workers={workers}, source={source})"
    )
    return 0 if any(is_routable(result) for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
