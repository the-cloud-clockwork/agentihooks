"""Live check that the installed build counts a Codex connection record only while its server runs on this machine, and
lists no login that expired long ago; played with made up records and a made up login."""

import base64
import json
import os
import socket
import time
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

NAME = "probe"
DAY_S = 86_400


def _login(days: int) -> str:
    claims = json.dumps({"exp": int(time.time()) + days * DAY_S}).encode()
    return f"check.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.check"


def _records() -> list[str]:
    from scripts.codex_session import supervisor
    from scripts.codex_session.binding import CONNECTED, TransportRecord

    here, pid = socket.gethostname(), os.getpid()
    started = supervisor.start_time(pid) or 0
    made = {"living": (here, started), "dead": (here, started + 1), "elsewhere": (f"not-{here}", started)}
    return [
        json.dumps(
            asdict(
                TransportRecord(
                    name,
                    1,
                    NAME,
                    NAME,
                    NAME,
                    f"unix:///{name}",
                    server_pid=pid,
                    server_start_identity=identity,
                    host_id=host,
                    account=name,
                    state=CONNECTED,
                )
            )
        )
        for name, (host, identity) in made.items()
    ]


def _no_other_hive(harness: str) -> dict[str, int]:
    return {}


def living() -> bool:
    """Whether only the record of a running server counts and only the login that expired lately has a row."""
    from hooks.context import account_sessions
    from scripts import agents_quota
    from scripts.account_names import CODEX_TOKEN_PREFIX
    from scripts.codex_session import binding

    environ = {f"{CODEX_TOKEN_PREFIX}{name}": _login(days) for name, days in (("late", -1), ("gone", -30))}
    with (
        TemporaryDirectory() as empty,
        patch.object(binding, "transport_records", _records),
        patch.object(account_sessions, "hive_held", _no_other_hive),
        patch.object(account_sessions, "_LAST_HELD", set[tuple[str, str]]()),
        patch.dict(os.environ, {"AGENTIHOOKS_RUNTIME_BACKEND": "local"}),
    ):
        counted = account_sessions.codex_sessions_by_account(Path(empty))
    listed = [row.account for row in agents_quota.refused_rows(environ, counted, time.time())]
    line = agents_quota.render([], 0, agents_quota.unlisted_sessions([], {"codex": counted})).splitlines()[-1]
    return counted == {"living": 1} and listed == ["late"] and line.endswith("codex living 1")
