import argparse
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import naming

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("engineer", "planner")
SESSIONS = {
    profile: tuple(naming.build("engineer", "123456", number) for number in (2 * index + 1, 2 * index + 2))
    for index, profile in enumerate(PROFILES)
}
PLAY = "from pathlib import Path; import sys; from scripts.feature_checks.doctrine_reload import played; sys.exit(0 if played(Path(sys.argv[1])) else 1)"


def _home(root: Path, profile: str, version: str) -> Path:
    from scripts.profiles import doctrine, homes

    home = root / homes.HOMES / profile / version / "claude"
    (home / doctrine.DIR / "docs").mkdir(parents=True)
    rows: list[dict[str, str]] = []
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


def _marker(profile: str) -> dict[str, Any] | None:
    from hooks import config

    path = config.AGENTIHOOKS_HOME / "force_refresh" / f"rules-{profile}.json"
    return cast(dict[str, Any], json.loads(path.read_text())) if path.exists() else None


def _notice(profile: str) -> bool:
    from hooks.context.injection_budget import units

    marker = _marker(profile)
    if marker is None:
        return False
    payload = marker["payload"]
    expected = [
        part
        for kind in ("Changed", "Added", "Removed")
        for part in (f"{kind}: 18", f"rule/{kind.lower()}-000 → doctrine://rule/{kind.lower()}-000")
    ]
    return (
        len(payload) <= 2_000
        and units(payload) <= 2_000
        and all(part in payload for part in expected)
        and "and " in payload
        and "FULL DOCTRINE" not in payload
        and marker["pending"] == [session for sessions in SESSIONS.values() for session in sessions]
    )


def _delivered(profile: str, sessions: tuple[str, ...], expected: str = "") -> bool:
    from hooks.context import rules_refresh

    marker = _marker(profile)
    if marker is None:
        return False
    heard: list[str] = []
    with patch.object(rules_refresh, "inject_context", heard.append):
        for number, session in enumerate(sessions, 1):
            rules_refresh.maybe_inject(session)
            if len(heard) != number:
                return False
            if expected:
                if expected not in heard[-1]:
                    return False
            elif heard[-1] != marker["payload"]:
                return False
            rules_refresh.maybe_inject(session)
            if len(heard) != number:
                return False
    remaining = _marker(profile)
    return remaining is None or all(session not in remaining["pending"] for session in sessions)


def _reload(root: Path, rendered: list[str], requests: list[tuple[str, str]]) -> bool:
    from scripts import mcp_daemon
    from scripts.doctrine import cli
    from scripts.profiles import homes

    with redirect_stdout(io.StringIO()):
        if cli.main(["reload"]) != 0:
            return False
    if rendered != list(PROFILES) or requests != [("POST", mcp_daemon.RELOAD_PATH)]:
        return False
    if (root.parent / "mcp-catalog").exists() or not all(_notice(profile) for profile in PROFILES):
        return False
    for profile in PROFILES:
        home = root / homes.HOMES / profile / homes.CURRENT / "claude"
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}):
            if not _delivered(profile, SESSIONS[profile]):
                return False
    return _inline(root, requests)


def _inline(root: Path, requests: list[tuple[str, str]]) -> bool:
    from scripts import mcp_daemon
    from scripts.profiles import native
    from scripts.targets import claude_target

    install = claude_target.installer()

    inline = root / "inline"
    inline.mkdir()
    (inline / "CLAUDE.md").write_text("INLINE WHOLE RULE")
    catalog = root.parent / "mcp-catalog"
    catalog.mkdir()
    output = io.StringIO()
    with (
        patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(inline)}),
        patch.object(native, "refresh", return_value=False),
        redirect_stdout(output),
    ):
        install._cmd_refresh_rules(argparse.Namespace(profile="inline", dry_run=False, clear=False))
        delivered = _delivered(
            "inline", tuple(session for group in SESSIONS.values() for session in group), "INLINE WHOLE RULE"
        )
    return (
        delivered
        and not catalog.exists()
        and "agentihooks doctrine reload" in output.getvalue()
        and requests == [("POST", mcp_daemon.RELOAD_PATH)] * 2
    )


def played(folder: Path) -> bool:
    from hooks import config
    from hooks.context import broadcast
    from scripts import mcp_daemon, targets
    from scripts.profiles import render
    from scripts.targets import claude_target

    install = claude_target.installer()
    root = folder / "profiles"
    homes = {profile: _home(root, profile, "before") for profile in PROFILES}
    catalog = folder / "mcp-catalog"
    catalog.mkdir()
    (catalog / "old.json").write_text("{}")
    rendered: list[str] = []
    requests: list[tuple[str, str]] = []

    def render_home(profile: str, **kwargs: Any) -> Path:
        rendered.append(profile)
        return _home(root, profile, f"after-{len(rendered)}")

    def rerender(target: str, skip: list[str]) -> list[str]:
        keys = [profile for profile in PROFILES if profile not in skip]
        for profile in keys:
            render_home(profile)
        return keys

    def answer(method: str, path: str) -> dict[str, str]:
        requests.append((method, path))
        return {"status": "ok"}

    with (
        patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(homes[PROFILES[0]])}),
        patch.object(config, "AGENTIHOOKS_HOME", folder),
        patch.object(install, "AGENTIHOOKS_STATE_DIR", folder),
        patch.object(targets, "SUPPORTED_TARGETS", ("claude",)),
        patch.object(render, "render_claude", render_home),
        patch.object(render, "rendered_profiles", return_value=list(PROFILES)),
        patch.object(render, "rerender", rerender),
        patch.object(
            broadcast,
            "_load_sessions",
            return_value={session: {"status": "alive"} for group in SESSIONS.values() for session in group},
        ),
        patch.object(mcp_daemon, "configured_host", return_value="127.0.0.1"),
        patch.object(mcp_daemon, "configured_port", return_value=1),
        patch.object(mcp_daemon, "port_open", return_value=True),
        patch.object(mcp_daemon, "_answer", side_effect=answer),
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
