"""The hive parity probes: herdr, gws, OpenBao, conditions and crons read as names and states, never values."""

import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from scripts import gws_credentials, herdr_host, openbao_kv

TIMEOUT_S = 5
UNKNOWN = "unknown"
LOOKUP = "/v1/auth/token/lookup-self"
REFUSED = (401, 403)
OPEN = ("ready", "active", "pending")


class Records(Protocol):
    def records(self) -> list[dict[str, Any]]: ...


def _run(argv: list[str], environ: Mapping[str, str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, env=dict(environ), timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def herdr(environ: Mapping[str, str]) -> list[str]:
    """The installed herdr version and whether its server answers a workspace list."""
    exe = herdr_host.binary()
    if exe is None:
        return ["server=missing", "version=missing"]
    version = _run([exe, "--version"], environ)
    words = version.stdout.split() if version is not None and version.returncode == 0 else []
    server = _run([exe, "workspace", "list"], environ)
    answers = server is not None and server.returncode == 0
    return [f"server={'answers' if answers else 'silent'}", f"version={words[-1] if words else UNKNOWN}"]


def _gws_status(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT_S, check=False).stdout


def gws() -> list[str]:
    """Whether gws is installed and whether gws auth status reads its login as valid."""
    if shutil.which("gws") is None:
        return ["installed=no", "login=missing"]
    reason = gws_credentials.check(_gws_status)
    login = "authenticated" if not reason else UNKNOWN if reason.endswith("timed out") else "unauthenticated"
    return ["installed=yes", f"login={login}"]


def _lookup(bao: openbao_kv.OpenBao) -> str:
    request = urllib.request.Request(f"{bao.url.rstrip('/')}{LOOKUP}", headers={"X-Vault-Token": bao.token})
    opener = bao.opener or urllib.request.urlopen
    try:
        with opener(request, timeout=TIMEOUT_S):
            return "ok"
    except urllib.error.HTTPError as exc:
        return "refused" if exc.code in REFUSED else UNKNOWN
    except (OSError, ValueError):
        return UNKNOWN


def openbao(environ: Mapping[str, str], opener: Callable[..., Any] | None = None) -> list[str]:
    """Whether the OpenBao address and token are set and whether the token's own lookup is accepted."""
    bao = openbao_kv.from_env(environ, opener)
    return [
        "address=set" if environ.get(openbao_kv.URL_ENV) else "address=missing",
        f"lookup={_lookup(bao) if bao else 'skipped'}",
        "token=present" if environ.get(openbao_kv.TOKEN_ENV) else "token=missing",
    ]


def conditions() -> list[str]:
    """The file name of every condition installed from a trusted layer."""
    from hooks.context.conditions import inventory

    return sorted({entry["file"] for entry in inventory()["conditions"]})


def crons(on: Records | None = None) -> list[str]:
    """The owner and schedule of every open cron in this machine's scheduler, which holds only its own seats' crons;
    the scheduler is read without starting its service."""
    from scripts.scheduler.core import Scheduler

    records = (on or Scheduler()).records()
    return sorted(
        {
            f"{record['owner']} {record['expression']}"
            for record in records
            if record["kind"] == "cron" and record["state"] in OPEN
        }
    )
