"""Live check that the loaded bundle's Google client secret dependency skips where no shared sign in file is."""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, cast

DEPENDENCY = "google-mcp-client-secret"
SERVER = {"type": "http", "url": "https://docsmcp.googleapis.com/mcp/v1", "oauth": {"clientId": "fresh-session-check"}}


def _skips(command: tuple[str, ...], home: str) -> bool:
    """Whether the command passes and says it skipped, with nothing of this session in reach but the programs."""
    from scripts import dependency_environment, deps_preflight

    env = {"HOME": home, "PATH": dependency_environment.executable_path()}
    try:
        done = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=deps_preflight.CHECK_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.startswith("skipped:")


def skipped() -> bool:
    """Whether check and install of the dependency both skip in a home with a Google server and no shared file."""
    from hooks.context import profile_chain
    from scripts import deps_preflight

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    if bundle is None:
        return False
    layer = cast(Path, chain.layer_root(bundle))
    manifest = layer / "deps.json"
    declared = deps_preflight.declared([manifest]) if manifest.is_file() else []
    found = next((dep for dep in declared if dep.id == DEPENDENCY), None)
    if found is None:
        return False
    with tempfile.TemporaryDirectory() as home:
        login = Path(home, ".claude")
        login.mkdir()
        (login / "skills").symlink_to(layer.resolve() / ".claude" / "skills")
        Path(home, ".claude.json").write_text(json.dumps({"mcpServers": {"google-docs": SERVER}}))
        return _skips(found.check, home) and _skips(found.install, home)
