import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
LEDGER = "https://ledger.example.test"


def probe() -> bool:
    from scripts.hive import auth, cli, join
    from scripts.swarm import naming
    from scripts.swarm_ledger import ledger_link

    member = naming.build("engineer", "000001", 1)
    with TemporaryDirectory(prefix="invite-ledger-") as folder:
        root = Path(folder)
        home = root / "joined"
        invite = root / "invite"
        invite.write_text(
            cast(Any, auth).env_text("https://hive.example.test", {"id": member, "ledger_credential": "probe"})
            + f"AGENTIHOOKS_SWARM_URL={LEDGER}\n"
        )
        with (
            patch.dict(os.environ, {"AGENTIHOOKS_HOME": str(home)}, clear=True),
            patch.object(cli, "_post", return_value={"id": member}),
        ):
            joined = join.enroll(invite, os.environ)
        saved = dotenv_values(home / auth.ENV_FILE, interpolate=False)
        return joined == member and saved.get("SWARM_URL") == LEDGER and cast(Any, ledger_link).base(saved) == LEDGER


def holds() -> bool:
    command = [sys.executable, "-m", "scripts.feature_checks.invite_ledger_address"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
