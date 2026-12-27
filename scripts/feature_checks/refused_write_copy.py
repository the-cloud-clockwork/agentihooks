"""Live check that a refused ledger write gives the writer's kept copy back with none of its changes, so the next write
copies no whole ledger under the lock. It writes a throwaway SQLite ledger in a child whose home is a temporary folder
and that knows no ledger database."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SLUG = "probe"
CONTENT = {"title": "Probe", "phases": [{"title": "Proof", "description": "d"}, {"title": "Quiet", "description": "d"}]}


def refusing(doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply_op: Any) -> bool:
    """Change the ledger and then refuse the write, as a late revision conflict does."""
    apply_op(doc, op, ctx)
    doc["phases"][0]["title"] = "refused"
    raise ValueError("revision conflict")


def said(name: str) -> list[dict[str, str]]:
    return [{"op": "add", "id": name, "thread": "chat", "text": name}]


def given_back() -> bool:
    """Whether a refused write gives back a copy equal to the stored ledger, its untouched phase not copied again, and
    the next write lands alone."""
    from scripts.swarm_ledger import storage

    with tempfile.TemporaryDirectory() as home:
        repository = cast(Any, storage.build(Path(home) / "ledger.sqlite3"))
        repository.create(SLUG, CONTENT, size="swarm")
        repository.apply_ops(SLUG, ops=said("first"))
        quiet = repository.current(SLUG).writer["phases"][1]
        try:
            repository.apply_ops(SLUG, ops=said("refused"), gate=SimpleNamespace(apply=refusing))
        except ValueError:
            entry = repository.current(SLUG)
            kept = entry.writer == entry.state and entry.writer["phases"][1] is quiet
        else:
            return False
        repository.apply_ops(SLUG, ops=said("next"))
        stored = cast(Any, storage.build(Path(home) / "ledger.sqlite3")).get_document(SLUG)
    named = [message["id"] for message in stored["chat"]]
    return kept and named == ["first", "next"] and stored["phases"][0]["title"] == "Proof"


def keeps_copy() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks"}
        env.pop(URL, None)
        command = [sys.executable, "-m", "scripts.feature_checks.refused_write_copy"]
        try:
            child = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not given_back())
