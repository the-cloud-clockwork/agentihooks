"""Live check that the Claude and Codex homes of the operator's profile, rendered on Linux from the loaded bundle, name
no tool server that needs a Windows program and keep the browser server. Nothing is started but the render."""

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from scripts.feature_checks.plain_profile import PROFILE

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 50


def _windows(words: str) -> bool:
    """Whether a command or an argument names a Windows program or path, also inside a longer shell line."""
    from profiles.environment import windows_drive

    return any(
        word.lower().endswith(".exe") or windows_drive(word) or re.match(r"[A-Za-z]:[\\/]|\\\\", word)
        for word in re.split(r"[\s\"'=;]+", words)
    )


def _servers(bundle: Path) -> list[dict[str, dict[str, Any]]]:
    """The tool servers of both homes, rendered from *bundle* by a new process that has a home of its own."""
    from hooks.context import profile_chain

    with TemporaryDirectory() as folder:
        out = Path(folder) / "out"
        render = [sys.executable, "-m", "scripts.profiles.render", "render", PROFILE, "--target", "codex"]
        subprocess.run(
            [*render, "--out", str(out), "--bundle", str(bundle)],
            cwd=ROOT,
            env={
                "HOME": folder,
                "AGENTIHOOKS_HOME": str(profile_chain.state_path().parent),
                "PATH": os.environ.get("PATH", os.defpath),
            },
            capture_output=True,
            timeout=SECONDS,
            check=True,
        )
        codex = next((out / "profiles" / ".homes" / PROFILE).glob("*/codex/config.toml"))
        claude = codex.parents[1] / "claude" / ".claude.json"
        return [json.loads(claude.read_text())["mcpServers"], tomllib.loads(codex.read_text())["mcp_servers"]]


def native() -> bool:
    """Whether both homes hold the browser server and no server names a Windows program; true on any other system."""
    from hooks.context import profile_chain
    from scripts.profiles import browser

    if sys.platform != "linux":
        print("not Linux: a Windows program is a native tool server here")
        return True
    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    return bundle is not None and all(
        servers.get(browser.NAME, {}).get("command")
        and not any(
            _windows(str(words))
            for server in servers.values()
            for words in (server.get("command", ""), *server.get("args", ()))
        )
        for servers in _servers(bundle)
    )
