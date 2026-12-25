"""Live check that the installed hive and hub code names no Redis client, that a member's saved login holds no Redis
address and that a hive command on a swarm still on Redis is refused with the release that moves its keys. It runs in a
process of its own, so no service that loads the registered checks reaches the hive command line."""

import ast
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
CLIENT = ("redis", "scripts.storage.redis_backend")
MOVES = "2.17.1581"
ON_REDIS = {"AGENTIHOOKS_SWARM_STORE": "redis", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0"}


def _names_client(path: Path) -> bool:
    """Whether the file imports the Redis client, type checking blocks and import_module calls included."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.update((node.module, *(f"{node.module}.{alias.name}" for alias in node.names)))
        elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("import_module") and node.args:
            if isinstance(node.args[0], ast.Constant):
                found.add(str(node.args[0].value))
    return any(name == client or name.startswith(f"{client}.") for name in found for client in CLIENT)


def clean(root: Path = ROOT) -> bool:
    """Whether the hive and hub folders hold modules and none of them names the client."""
    modules = [path for part in ("hive", "hub") for path in (root / "scripts" / part).rglob("*.py")]
    return bool(modules) and not any(map(_names_client, modules))


def _saved() -> str:
    from scripts.hive import auth

    logins: Any = auth
    return logins.env_text("https://hive.example", {"id": "probe", "name": "probe", "ledger_credential": "probe"})


def _refusal() -> tuple[int, str]:
    from scripts.hive import cli

    err = io.StringIO()
    with patch.dict(os.environ, ON_REDIS), redirect_stdout(io.StringIO()), redirect_stderr(err):
        return cli.main(["list"]), err.getvalue()


def probe() -> bool:
    """Whether the modules, the saved login and the refusal all hold."""
    saved = _saved()
    code, told = _refusal()
    return clean() and "AGENTIHOOKS_HIVE_ID=probe" in saved and "REDIS" not in saved and code == 1 and MOVES in told


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_members_without_redis"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
