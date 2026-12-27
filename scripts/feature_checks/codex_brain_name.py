"""Live check that a Codex install takes out the direct brain server it wrote once the shared server serves the brain and
gives its name up, so a server the user adds under that name outlives the next install. It is played in a new process,
by the Python of the installed agentihooks command, over a user home of its own."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
OURS = {"type": "http", "url": "http://localhost:2/mcp"}
MINE = {"url": "https://mine.example.test/mcp"}


def _installed(shipped: dict[str, Any], added: dict[str, Any]) -> dict[str, Any]:
    """The servers Codex reads after an install that ships these, over a list the user added to."""
    from scripts.targets import get_adapter

    adapter: Any = get_adapter("codex")
    path = adapter.home() / "config.toml"
    doc = adapter._load_toml(path)
    doc.setdefault("mcp_servers", {}).update(added)
    adapter._dump_toml(path, doc)
    adapter.register_hooks_utils("")
    adapter.register_mcp(shipped)
    adapter.post_install_reconcile([], "")
    return adapter._load_toml(path).unwrap()["mcp_servers"]


def played(folder: Path) -> bool:
    """Whether it holds for the Codex home under ``folder``, the user home of this process."""
    from scripts.profiles import brain_server, doctrine
    from scripts.swarm import brain_binding
    from scripts.targets import get_adapter

    home = get_adapter("codex").home()
    if not home.is_relative_to(folder):
        return False
    index = home / doctrine.DIR / doctrine.INDEX
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": [], "connectors": {brain_server.NAME: {}}}))

    async def serves_the_brain(*_: object) -> list[str]:
        return [f"{brain_server.NAME}_kb_search"]

    here = patch.object(tool_deps, "servers_run_elsewhere", return_value=False)
    with here, patch.object(brain_server, "_ask", serves_the_brain):
        first = _installed({brain_binding.SERVER: OURS}, {})
        second = _installed({}, {brain_binding.SERVER: MINE})
    return brain_binding.SERVER not in first and second.get(brain_binding.SERVER) == MINE


def read() -> bool:
    """Whether it holds in a new process that carries no variable of this session."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [
                str(tool_deps.command_python() or sys.executable),
                "-m",
                "scripts.feature_checks.codex_brain_name",
                folder,
            ],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if played(Path(sys.argv[1])) else 1)
