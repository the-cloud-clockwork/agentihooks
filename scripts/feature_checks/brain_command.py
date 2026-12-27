"""Live check of the brain command: a home that names a brain connector is refreshed and reported by it alone, and a home
that names none by the brain adapter. Each home is a folder of its own, so no broadcast of this machine is touched."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
COMMAND = [sys.executable, "-m", "scripts.entry"]
SECONDS = 60
EVERY = "7"
CONNECTOR = """
from hooks.connectors.contract import Block

class Brain:
    every = 3
    def start(self, event): return []
    prompt = compact = start
    def refresh(self, event): return [Block("text of the connector", channel="brain")]
    def status(self, event): return {"answers": "connector"}
"""


def _install(folder: Path) -> None:
    """Offer the connector the way an installed package does."""
    record = folder / "brain_of_check-1.dist-info"
    record.mkdir(parents=True)
    (record / "METADATA").write_text("Metadata-Version: 2.1\nName: brain-of-check\nVersion: 1\n")
    (record / "entry_points.txt").write_text("[agentihooks.connectors]\nbrain = brain_of_check:Brain\n")
    (folder / "brain_of_check.py").write_text(CONNECTOR)


def _asked(root: Path, connectors: dict[str, dict[str, int]]) -> tuple[list[str], list[str]]:
    """Who published after a refresh, and the lines of the status, in a home that names these connectors."""
    (root / "home" / "doctrine").mkdir(parents=True)
    (root / "home" / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "connectors": connectors}))
    (root / "feed").mkdir()
    (root / "feed" / "one.md").write_text("text of the adapter")
    _install(root / "packages")
    broadcasts = root / "broadcast.json"
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(root),
        "CLAUDE_CONFIG_DIR": str(root / "home"),
        "PYTHONPATH": str(root / "packages"),
        "BROADCAST_FILE": str(broadcasts),
        "BRAIN_ENABLED": "true",
        "BRAIN_SOURCE_TYPE": "file",
        "BRAIN_SOURCE_PATH": str(root / "feed"),
        "BRAIN_REFRESH_TOOL_CALLS": EVERY,
    }

    def run(action: str) -> str:
        command = [*COMMAND, "brain", action]
        done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=SECONDS, check=True)
        return done.stdout

    run("refresh")
    stored = broadcasts.read_text() if broadcasts.is_file() else "[]"
    return [row["source"] for row in json.loads(stored)], run("status").splitlines()


def asks_connector() -> bool:
    with TemporaryDirectory() as folder, ThreadPoolExecutor(2) as pool:
        named = pool.submit(_asked, Path(folder) / "named", {"brain": {}})
        plain = pool.submit(_asked, Path(folder) / "plain", {})
        (by_connector, reported), (by_adapter, told) = named.result(), plain.result()
    return (
        by_connector == ["connector:brain"]
        and "  answers:    connector" in reported
        and by_adapter == []
        and "  entries:    1" in told
        and f"  refresh:    every {EVERY} tool calls" in told
    )
