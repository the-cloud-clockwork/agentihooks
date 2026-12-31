"""Live check that a login is signed in on the machine that holds the browser of its account and by one machine at a
time, over a made up Chrome folder, bundle and record store. It opens no page and starts no program."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts import master_claude_login as login
from scripts import master_login_browser
from scripts import master_login_profiles as profiles
from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.routing import login_clock_state as state

EMAIL, SERVER, COMMAND = "probe@example.com", "probe-browser", "probe-browser"


def _machine(root: Path) -> dict[str, str]:
    """A machine whose Chrome folder is named, with one signed in account and the row of its browser server."""
    chrome, profile, programs = root / "own-chrome", root / "bundle" / "profiles" / "probe", root / "bin"
    (chrome / "Default").mkdir(parents=True)
    cache = {"Default": {"user_name": EMAIL, "name": "Probe"}}
    (chrome / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    (profile / ".claude").mkdir(parents=True)
    entry: dict[str, object] = {"command": COMMAND, "args": []}
    (profile / ".claude" / ".mcp.json").write_text(json.dumps({"mcpServers": {SERVER: entry}}))
    (profile / "login-browsers.json").write_text(json.dumps({EMAIL: SERVER}))
    programs.mkdir()
    for name in ("google-chrome", COMMAND):
        (programs / name).write_text("#!/bin/sh\n")
        (programs / name).chmod(0o755)
    return {"HOME": str(root), "PATH": str(programs), "AGENTIHOOKS_LOGIN_CHROME_FOLDER": str(chrome)}


def _held_here_only(environ: Mapping[str, str]) -> bool:
    try:
        profiles.completed(1, profiles.select(1, EMAIL, environ, "Default"), EMAIL, environ)
    except profiles.ProfileRefused:
        return False
    elsewhere = {name: environ[name] for name in ("HOME", "PATH")}
    return master_login_browser.held(EMAIL, environ) and not master_login_browser.held(EMAIL, elsewhere)


def _one_at_a_time() -> bool:
    with state.alone():
        try:
            with state.alone():
                return False
        except login.LoginRefused:
            pass
    with state.alone():
        pass
    return True


def chosen() -> bool:
    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")
    with TemporaryDirectory() as folder:
        root = Path(folder)
        environ = _machine(root)
        with (
            patch.dict(os.environ, environ),
            patch.object(profiles.sys, "platform", "linux"),
            patch.object(login.hooks_config, "AGENTIHOOKS_HOME", root / "state"),
            patch.object(profiles.profile_chain, "read_state", return_value={"bundle": {"path": str(root / "bundle")}}),
            patch.object(state.swarm_store, "connect", return_value=SimpleNamespace(redis=None)),
            patch.object(state.hive_state, "records", return_value=shared),
        ):
            return _held_here_only(environ) and _one_at_a_time()


if __name__ == "__main__":
    raise SystemExit(0 if chosen() else 1)
