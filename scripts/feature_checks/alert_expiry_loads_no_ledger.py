"""Live check that the page servers' upkeep ends an old alert and keeps no copy of its ledger. It writes a throwaway
SQLite ledger in a child whose home is a temporary folder and that knows no ledger database."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SLUG = "probe"
HOUR_MS = 3600000
TASK = {"title": "Probe", "phase": "p1", "lane": "eng", "description": "Done when the old alert is closed."}
CONTENT = {"title": "Probe", "phases": [{"title": "Proof", "description": "d"}], "tasks": [TASK]}
ALERT = {
    "id": "al-0-0",
    "text": "refused",
    "source": "sync",
    "target": "master",
    "state": "open",
    "rev": 1,
    "writer": "boss",
    "item": "tasks/t1",
}


def ended() -> bool:
    """Whether one upkeep pass closes an alert past its hour with no copy of the ledger left in this process."""
    from scripts.swarm_ledger import api_service

    server = cast(Any, api_service.server)
    stored = server.stored
    stored.create(SLUG, CONTENT, size="swarm")
    document = stored.export_document(SLUG)
    document["alerts"] = [{**ALERT, "at": server.core.now_ms() - HOUR_MS}]
    stored.import_document(SLUG, document, replace=True)
    stored.forget()
    api_service.expire_alerts()
    copies = stored.generations()
    [alert] = stored.read(SLUG, "alerts")["alerts"]
    return SLUG not in copies and (alert["state"], alert.get("closed_by")) == ("done", "boss")


def holds() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks", "LEDGER_DIR": f"{home}/ledger"}
        env.pop(URL, None)
        command = [sys.executable, "-m", "scripts.feature_checks.alert_expiry_loads_no_ledger"]
        try:
            child = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    from scripts.swarm_ledger import composition

    composition.wire()
    raise SystemExit(not ended())
