import argparse
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts.swarm import naming

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("engineer", "planner")
SESSIONS = tuple(naming.build("engineer", "123456", number) for number in (1, 2))
PLAY = "from pathlib import Path; import sys; from scripts.feature_checks.doctrine_reload import played; sys.exit(0 if played(Path(sys.argv[1])) else 1)"


def _home(root: Path, profile: str, version: str) -> Path:
    from scripts.profiles import doctrine, homes

    home = root / homes.HOMES / profile / version / "claude"
    (home / doctrine.DIR / "docs").mkdir(parents=True)
    rows = []
    for kind in ("changed", "removed" if version == "before" else "added"):
        for number in range(18):
            name = f"rule/{kind}-{number:03d}"
            file = f"{doctrine.DIR}/docs/{len(rows):03d}.md"
            (home / file).write_text(f"FULL DOCTRINE {profile} {version} {name}")
            rows.append({"id": name, "group": "rule", "file": file})
    (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"docs": rows}))
    (home / "CLAUDE.md").write_text(f"{profile} {version}")
    pointer = home.parent.parent / homes.CURRENT
    pointer.unlink(missing_ok=True)
    pointer.symlink_to(home.parent.name)
    return pointer / "claude"


def _notice(profile: str) -> bool:
    from hooks.context import rules_refresh
    from hooks.context.injection_budget import units

    marker = rules_refresh._load_marker(profile)
    if marker is None:
        return False
    payload = marker["payload"]
    expected = [
        part
        for kind in ("Changed", "Added", "Removed")
        for part in (f"{kind}: 18", f"rule/{kind.lower()}-000 → doctrine://rule/{kind.lower()}-000")
    ]
    print(
        f"notice {profile}: {len(payload)} chars; pending {marker['pending']}; parts {[part in payload for part in expected]}"
    )
    return (
        len(payload) <= 2_000
        and units(payload) <= 2_000
        and all(part in payload for part in expected)
        and "and " in payload
        and "FULL DOCTRINE" not in payload
        and marker["pending"] == list(SESSIONS)
    )


def _delivered(profile: str) -> bool:
    from hooks.context import rules_refresh

    if not _notice(profile):
        return False
    marker = rules_refresh._load_marker(profile)
    if marker is None:
        return False
    heard: list[str] = []
    with patch.object(rules_refresh, "inject_context", heard.append):
        for number, session in enumerate(SESSIONS, 1):
            rules_refresh.maybe_inject(session)
            if heard != [marker["payload"]] * number:
                return False
            rules_refresh.maybe_inject(session)
            if len(heard) != number:
                return False
    return rules_refresh._load_marker(profile) is None


def _reload(root: Path, rendered: list[str], requests: list[tuple[str, str]]) -> bool:
    from hooks.context import rules_refresh
    from scripts import install, mcp_daemon
    from scripts.doctrine import cli

    output = io.StringIO()
    with redirect_stdout(output):
        if cli.main(["reload"]) != 0:
            return False
        install._cmd_refresh_rules(argparse.Namespace(profile=PROFILES[0], dry_run=True, clear=False))
    print(output.getvalue())
    print(f"rendered {rendered}; requests {requests}")
    if "agentihooks doctrine reload" not in output.getvalue():
        return False
    if rendered != list(PROFILES) or requests != [("POST", mcp_daemon.RELOAD_PATH)]:
        return False
    if (root.parent / "mcp-catalog").exists():
        return False
    for profile in PROFILES:
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(root / ".homes" / profile / "current" / "claude")}):
            if not _delivered(profile):
                return False
    inline = root / "inline"
    inline.mkdir()
    (inline / "CLAUDE.md").write_text("INLINE WHOLE RULE")
    return "INLINE WHOLE RULE" in rules_refresh.home_rules(inline)


def played(folder: Path) -> bool:
    from hooks import config
    from hooks.context import broadcast
    from scripts import install, mcp_daemon, targets
    from scripts.profiles import render

    root = folder / "profiles"
    homes = {profile: _home(root, profile, "before") for profile in PROFILES}
    catalog = folder / "mcp-catalog"
    catalog.mkdir()
    (catalog / "old.json").write_text("{}")
    rendered: list[str] = []
    requests: list[tuple[str, str]] = []

    def render_home(profile: str, **kwargs: Any) -> Path:
        rendered.append(profile)
        return _home(root, profile, "after")

    def rerender(target: str, skip: list[str]) -> list[str]:
        keys = [profile for profile in PROFILES if profile not in skip]
        for profile in keys:
            render_home(profile)
        return keys

    with (
        patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(homes[PROFILES[0]])}),
        patch.object(config, "AGENTIHOOKS_HOME", folder),
        patch.object(install, "AGENTIHOOKS_STATE_DIR", folder),
        patch.object(targets, "SUPPORTED_TARGETS", ("claude",)),
        patch.object(render, "render_claude", render_home),
        patch.object(render, "rendered_profiles", return_value=list(PROFILES)),
        patch.object(render, "rerender", rerender),
        patch.object(broadcast, "_load_sessions", return_value=dict.fromkeys(SESSIONS, {"status": "alive"})),
        patch.object(mcp_daemon, "configured_host", return_value="127.0.0.1"),
        patch.object(mcp_daemon, "configured_port", return_value=1),
        patch.object(mcp_daemon, "port_open", return_value=True),
        patch.object(mcp_daemon, "_answer", side_effect=lambda method, path: requests.append((method, path)) or {}),
    ):
        return _reload(root, rendered, requests)


def holds() -> bool:
    with TemporaryDirectory() as folder:
        result = subprocess.run(
            [sys.executable, "-c", PLAY, folder],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=30,
        )
    return result.returncode == 0
