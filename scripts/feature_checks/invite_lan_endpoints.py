"""Live check that the installed hive invite command gives a LAN machine the LAN endpoints of the settings, a tailnet
machine the addresses it copies, and refuses a LAN invite whose settings are missing. It runs in a process of its own,
so no service that loads the registered checks reaches the hive command line, and it mints and writes nothing."""

import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

if TYPE_CHECKING:
    from scripts.hive.invite import Request

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
URL, LEDGER = "https://lan.example:8770", "https://lan.example:8765"
LAN = {"AGENTIHOOKS_HIVE_LAN_URL": URL, "AGENTIHOOKS_HIVE_LAN_LEDGER_URL": LEDGER}
VAULT = {"OPENBAO_URL": "http://127.0.0.1:1", "OPENBAO_TOKEN": "probe"}
COPY = ["invite", "probe", "--like", "probe"]


def _identity(_redis: Any, label: str) -> tuple[str, str]:
    return label, label


def _asked(argv: list[str], settings: dict[str, str]) -> "Request | None":
    """The request the command hands to the builder, or None when it refuses."""
    from scripts.hive import cli, invite

    seen: list[Request] = []

    def build(_redis: Any, _bao: Any, request: "Request") -> str:
        seen.append(request)
        return ""

    quiet = io.StringIO()
    with (
        patch.dict(os.environ, {**VAULT, **settings}, clear=True),
        patch.object(cli, "redis_client", lambda: None),
        patch.object(invite, "identity", _identity),
        patch.object(invite, "invite", build),
        redirect_stdout(quiet),
        redirect_stderr(quiet),
    ):
        code = cli.main(argv)
    return seen[0] if code == 0 and seen else None


def probe() -> bool:
    """Whether both targets get their own addresses and the missing settings refuse."""
    lan, copied = _asked([*COPY, "--lan"], LAN), _asked(COPY, LAN)
    return (
        lan is not None
        and (lan.url, lan.swarm_url) == (URL, LEDGER)
        and copied is not None
        and (copied.like, copied.url, copied.swarm_url) == ("probe", None, None)
        and _asked([*COPY, "--lan"], {}) is None
    )


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.invite_lan_endpoints"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
