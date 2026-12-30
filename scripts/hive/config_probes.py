from contextvars import ContextVar

"""Hive parity probes: herdr, gws, OpenBao, conditions and crons, published as names and states only."""

import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

PROBE_TIMEOUT_S = 5
SECTIONS_TIMEOUT_S = 10.0
UNKNOWN = "unknown"
NO_MASTERS = "access=masters only"
LOOKUP_PATH = "/v1/auth/token/lookup-self"
TOKEN_HEADER = "X-Vault-Token"
RUNNING: dict[str, threading.Thread] = {}

Opener = Callable[..., AbstractContextManager[Any]]


_ERRORS: ContextVar[dict[str, str] | None] = ContextVar("hive_probe_errors", default=None)


def _diagnostic(name: str, message: str, environ: Mapping[str, str]) -> None:
    import re

    from hooks.secrets import redact

    errors = _ERRORS.get()
    if errors is None:
        return
    for key, value in environ.items():
        if value and re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|KEY", key.upper()):
            message = message.replace(value, "[redacted]")
    message = redact(message)
    message = re.sub(r"(?:[A-Za-z]:\\|/)[^\s]+", "[path]", message)
    errors[name] = " ".join(message.split())[:300]


def _run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, env=environ, timeout=PROBE_TIMEOUT_S)


def herdr(environ: Mapping[str, str]) -> list[str]:
    from scripts import herdr_host

    exe = herdr_host.binary()
    if exe is None:
        return ["installed=no"]
    words = _run([exe, "--version"], dict(environ)).stdout.split()
    try:
        result = _run([exe, "workspace", "list"], dict(environ))
        server = "answers" if result.returncode == 0 else "silent"
        if result.returncode:
            _diagnostic("herdr", f"exit {result.returncode}: {result.stderr or result.stdout}", environ)
    except subprocess.TimeoutExpired:
        server = "silent"
        _diagnostic("herdr", "terminal server timeout", environ)
    return [f"server={server}", f"version={words[-1] if words else UNKNOWN}"]


def gws(environ: Mapping[str, str]) -> list[str]:
    from scripts import gws_credentials
    from scripts.hive import master_services

    exe = shutil.which("gws")
    if exe is None:
        return ["installed=no"]
    if master_services.asks_hub(environ):
        return ["installed=yes", "login=per master"]
    problem = gws_credentials.check(lambda argv: _run([exe, *argv[1:]], dict(environ)).stdout)
    return ["installed=yes", f"login={'signed out' if problem else 'ok'}"]


def openbao(environ: Mapping[str, str], opener: Opener = urllib.request.urlopen) -> list[str]:
    from scripts import openbao_kv
    from scripts.hive import master_services

    url, token = environ.get(openbao_kv.URL_ENV), environ.get(openbao_kv.TOKEN_ENV)
    if not token and master_services.masterless(environ):
        return [NO_MASTERS]
    states = [f"address={'set' if url else 'missing'}", f"token={'present' if token else 'missing'}"]
    if not (url and token):
        return states
    try:
        headers = {TOKEN_HEADER: openbao_kv.header_token(token)}
        request = urllib.request.Request(url.removesuffix("/") + LOOKUP_PATH, headers=headers)
        with opener(request, timeout=PROBE_TIMEOUT_S):
            lookup = "ok"
    except openbao_kv.OpenBaoError as exc:
        lookup = "unreachable"
        _diagnostic("openbao", str(exc), environ)
    except urllib.error.HTTPError:
        lookup = "refused"
    except (urllib.error.URLError, OSError, ValueError):
        lookup = "unreachable"
    return sorted([*states, f"lookup={lookup}"])


def conditions(environ: Mapping[str, str]) -> list[str]:
    from hooks.context import conditions as installed

    found: dict[str, list[dict[str, Any]]] = installed.inventory()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return sorted({str(entry["key"]) for entry in found["conditions"]})


def crons(environ: Mapping[str, str]) -> list[str]:
    import scripts.scheduler
    from hooks.lifecycle import timer
    from scripts.swarm import scheduled_tick, seat_crons

    scripts.scheduler.Scheduler().records()  # pyright: ignore[reportUnknownMemberType]
    return sorted(
        {
            "scheduler=ready",
            f"{timer.UNIT} {timer.CRON}",
            f"{scheduled_tick.OWNER} {scheduled_tick.EXPRESSION}",
            *(f"{seat_crons.OWNER} {cron.expression}" for cron in seat_crons.CRONS),
        }
    )


PROBES: dict[str, Callable[[Mapping[str, str]], list[str]]] = {
    "herdr": herdr,
    "gws": gws,
    "openbao": openbao,
    "conditions": conditions,
    "crons": crons,
}


def _probe(
    name: str,
    probe: Callable[[Mapping[str, str]], list[str]],
    environ: Mapping[str, str],
    found: dict[str, list[str]],
    errors: dict[str, str] | None = None,
) -> None:
    token = _ERRORS.set(errors)
    try:
        found[name] = probe(environ)
    except Exception as exc:
        found[name] = [UNKNOWN]
        _diagnostic(name, f"{type(exc).__name__}: {exc}", environ)
    finally:
        _ERRORS.reset(token)


def sections(environ: Mapping[str, str]) -> dict[str, list[str] | dict[str, str]]:
    found: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    started: list[threading.Thread] = []
    for name, probe in PROBES.items():
        if (running := RUNNING.get(name)) is not None and running.is_alive():
            errors[name] = "previous probe still running"
            continue
        thread = threading.Thread(target=_probe, args=(name, probe, environ, found, errors), daemon=True)
        RUNNING[name] = thread
        thread.start()
        started.append(thread)
    deadline = time.monotonic() + SECTIONS_TIMEOUT_S
    for thread in started:
        thread.join(max(0.0, deadline - time.monotonic()))
    result: dict[str, list[str] | dict[str, str]] = {name: list(found.get(name, [UNKNOWN])) for name in PROBES}
    for name in PROBES:
        if name not in found:
            errors.setdefault(name, "probe deadline exceeded")
    if errors:
        result["probe_errors"] = dict(errors)
    return result
