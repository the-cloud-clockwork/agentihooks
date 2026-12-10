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
LOOKUP_PATH = "/v1/auth/token/lookup-self"
TOKEN_HEADER = "X-Vault-Token"
RUNNING: dict[str, threading.Thread] = {}

Opener = Callable[..., AbstractContextManager[Any]]


def _run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, env=environ, timeout=PROBE_TIMEOUT_S)


def herdr(environ: Mapping[str, str]) -> list[str]:
    from scripts import herdr_host

    exe = herdr_host.binary()
    if exe is None:
        return ["installed=no"]
    words = _run([exe, "--version"], dict(environ)).stdout.split()
    try:
        server = "answers" if _run([exe, "workspace", "list"], dict(environ)).returncode == 0 else "silent"
    except subprocess.TimeoutExpired:
        server = "silent"
    return [f"server={server}", f"version={words[-1] if words else UNKNOWN}"]


def gws(environ: Mapping[str, str]) -> list[str]:
    from scripts import gws_credentials

    exe = shutil.which("gws")
    if exe is None:
        return ["installed=no"]
    problem = gws_credentials.check(lambda argv: _run([exe, *argv[1:]], dict(environ)).stdout)
    return ["installed=yes", f"login={'signed out' if problem else 'ok'}"]


def openbao(environ: Mapping[str, str], opener: Opener = urllib.request.urlopen) -> list[str]:
    from scripts import openbao_kv

    url, token = environ.get(openbao_kv.URL_ENV), environ.get(openbao_kv.TOKEN_ENV)
    states = [f"address={'set' if url else 'missing'}", f"token={'present' if token else 'missing'}"]
    if not (url and token):
        return states
    request = urllib.request.Request(url.removesuffix("/") + LOOKUP_PATH, headers={TOKEN_HEADER: token})
    try:
        with opener(request, timeout=PROBE_TIMEOUT_S):
            lookup = "ok"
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
    name: str, probe: Callable[[Mapping[str, str]], list[str]], environ: Mapping[str, str], found: dict[str, list[str]]
) -> None:
    try:
        found[name] = probe(environ)
    except Exception:
        found[name] = [UNKNOWN]


def sections(environ: Mapping[str, str]) -> dict[str, list[str]]:
    """Every probe runs in a daemon thread under one deadline; a probe still hung from an earlier pass is not started
    again, so hung probes read unknown, the beat goes on and threads never pile up."""
    found: dict[str, list[str]] = {}
    started: list[threading.Thread] = []
    for name, probe in PROBES.items():
        if (running := RUNNING.get(name)) is not None and running.is_alive():
            continue
        thread = threading.Thread(target=_probe, args=(name, probe, environ, found), daemon=True)
        RUNNING[name] = thread
        thread.start()
        started.append(thread)
    deadline = time.monotonic() + SECTIONS_TIMEOUT_S
    for thread in started:
        thread.join(max(0.0, deadline - time.monotonic()))
    return {name: list(found.get(name, [UNKNOWN])) for name in PROBES}
