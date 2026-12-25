"""Live check that hive compare with the required flag, on a login that may not read the hive login records, prints one
line that says why and exits 1. It runs in a process of its own, so no service that loads the registered checks reaches
the administrator commands of the hive command line."""

import io
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

SECONDS = 60
REASON = "hive compare refused: --required reads the login record of every hive"


def told(error: Exception) -> bool:
    """Whether a member record read that ends in ``error`` leaves only the one line refusal and exit code 1."""
    from scripts.hive import auth, cli, registry

    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(cli, "redis_client", return_value=Mock()),
        patch.object(registry, "hives", return_value=[]),
        patch.object(auth, "members", side_effect=error),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            code = cli.main(["compare", "--required"])
        except type(error):
            return False
    lines = err.getvalue().splitlines()
    return code == 1 and not out.getvalue() and len(lines) == 1 and lines[0].startswith(REASON)


def probe() -> bool:
    """Whether the refusal of the database and the refusal of the message servers both end in the one line."""
    from scripts.events.bus import StateRefused
    from scripts.storage.errors import NotPermitted

    return told(NotPermitted("no permission")) and told(StateRefused("no permission"))


def refused() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_compare_refusal"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
