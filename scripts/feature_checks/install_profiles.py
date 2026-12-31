import json
import os
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PLAY = (
    "from pathlib import Path; "
    "from scripts.feature_checks.install_profiles import played; "
    "raise SystemExit(0 if played(Path.home()) else 1)"
)


def environment(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        "COPILOT_HOME": str(home / ".copilot"),
        "PATH": os.defpath,
    }


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _git(bundle: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(bundle),
            "-c",
            "user.name=Install Check",
            "-c",
            "user.email=install-check@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(bundle: Path) -> str:
    _git(bundle, "add", ".")
    _git(bundle, "commit", "-qm", "install check")
    return _git(bundle, "rev-parse", "HEAD")


def _homes(home: Path) -> bool:
    from hooks.context import rules_refresh
    from hooks.lifecycle import reinstall
    from scripts import deps_preflight, mcp_daemon
    from scripts.profiles import render
    from scripts.targets._common import install_module

    install = install_module()
    if not install.STATE_JSON.is_relative_to(home):
        raise RuntimeError("install check requires its own empty home")
    bundle = home / "bundle"
    source = bundle / "profiles" / "install-check" / "CLAUDE.md"
    _write(source.with_name("profile.yml"), "name: install-check\notel:\n  agent_class: engineer\n")
    _write(source, "INSTALL CHECK BEFORE\n")
    _git(bundle, "init", "-q", "-b", "dev")
    _commit(bundle)
    install._save_state({"bundle": {"path": str(bundle)}})

    def command(python: str, root: Path, name: str, *args: str) -> bool:
        if name == "init":
            install.cmd_init_unified(
                Namespace(
                    profile="install-check",
                    install_target="claude",
                    defer_profile_render="--defer-profile-render" in args,
                )
            )
        elif name == "refresh-rules":
            install._cmd_refresh_rules(Namespace(profile=None, clear=False, dry_run=False))
        return True

    with (
        patch.object(install, "_detect_venv", return_value=Path(sys.executable)),
        patch.object(install, "_python_can_import_hooks", return_value=True),
        patch.object(install, "_refuse_inside_rendered_home"),
        patch.object(install, "install_global"),
        patch.object(install, "_update_bashrc_block"),
        patch.object(deps_preflight, "ensure"),
        patch.object(rules_refresh, "_collect_pending_sessions", return_value=[]),
        patch.object(mcp_daemon, "reload", return_value=False),
    ):
        before = render.render_claude("install-check")
        if before is None:
            return False
        original = (before / "CLAUDE.md").read_text()
        with patch.object(render.homes, "fresh", wraps=render.homes.fresh) as built:
            render.rerender("claude")
            if int(built.call_count) != 0:
                return False
            _write(source, "INSTALL CHECK AFTER\n")
            _commit(bundle)
            with (
                patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(before), "AGENTIHOOKS_TARGET": "claude"}),
                patch.object(reinstall, "_install", command),
            ):
                if not reinstall.reinstall_once(sys.executable, ROOT, True):
                    return False
            latest = render.profile_dir("install-check")
            if (
                int(built.call_count) != 1
                or latest is None
                or "INSTALL CHECK AFTER" not in (latest / "claude" / "CLAUDE.md").read_text()
                or (before / "CLAUDE.md").read_text() != original
            ):
                return False
    for name in ("tests/check.py", "docs/check.md", "feature-map.d/check.json", ".github/workflows/check.yml"):
        old = _git(bundle, "rev-parse", "HEAD")
        _write(bundle / name, "check\n")
        if reinstall.runtime_moved([bundle], {str(bundle): old}, {str(bundle): _commit(bundle)}):
            return False
    old = _git(bundle, "rev-parse", "HEAD")
    _write(source, "INSTALL CHECK RUNTIME\n")
    return reinstall.runtime_moved([bundle], {str(bundle): old}, {str(bundle): _commit(bundle)})


def _brain(home: Path) -> bool:
    from scripts.profiles import brain_server

    entry = {
        "agentihooks": {
            "type": "http",
            "url": "https://shared.example.invalid/mcp",
            "headers": {brain_server.HOME: "/home/check", "X-Check-Mode": "first"},
        },
        "agentibrain": {"type": "http", "url": "https://brain.example.invalid/mcp"},
    }
    other_url = {**entry, "agentihooks": {**entry["agentihooks"], "url": "https://second.example.invalid/mcp"}}
    other_headers = {
        **entry,
        "agentihooks": {
            **entry["agentihooks"],
            "headers": {brain_server.HOME: "/home/check", "X-Check-Mode": "second"},
        },
    }
    expected = ["brain_feed"]
    with patch.object(brain_server, "_answer", return_value=expected) as asked:
        with brain_server.install_answers():
            if any(brain_server.proxied(entry, {}, home) != expected for _ in range(2)):
                return False
            if int(asked.call_count) != 1:
                return False
            for count, different in enumerate((other_url, other_headers), start=2):
                if brain_server.proxied(different, {}, home) != expected or int(asked.call_count) != count:
                    return False
            with patch.object(brain_server.brain_binding, "current", return_value={"mcp": "https://other.invalid/mcp"}):
                if brain_server.proxied(entry, {}, home) != expected or int(asked.call_count) != 4:
                    return False
        with brain_server.install_answers():
            return brain_server.proxied(entry, {}, home) == expected and int(asked.call_count) == 5


def _seats() -> bool:
    """A swarm start and an install leave each other's home alone, and the install renews both."""
    from scripts.profiles import render
    from scripts.swarm import brain_binding

    launch = {brain_binding.VARIABLE: json.dumps({"status": "refused", "reason": "install check"})}

    def started() -> tuple[Path | None, Path | None]:
        render.render_claude("install-check")
        plain = render.profile_dir("install-check")
        with patch.dict(os.environ, launch):
            render.render_claude("install-check")
            return plain, render.profile_dir("install-check")

    first = started()
    if first[0] == first[1] or render.rerender("claude") or started() != first:
        return False
    with patch.object(render, "_uncommitted", return_value=True):
        renewed = render.rerender("claude")
    latest = started()
    return len(renewed) == 2 and not {*first} & {*latest} and brain_binding.VARIABLE not in os.environ


def _tools(home: Path) -> bool:
    """A new tools folder changes nothing a home holds, and the browser server starts from the new one."""
    from scripts.profiles import browser

    held: list[object] = []
    said = ""
    link = home / ".local" / "bin" / "agentihooks"
    for name in ("first", "second"):
        folder = home / "tools" / name
        _write(folder / "python", f'#!/bin/sh\necho {name} "$@"\n')
        (folder / "python").chmod(0o755)
        (folder / "agentihooks").touch()
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to(folder / "agentihooks")
        entry = browser.spec()
        held.append(entry)
        said = subprocess.run([entry["command"], *entry["args"]], capture_output=True, text=True).stdout
    link.unlink()
    return held[0] == held[1] and said.split() == ["second", "-I", "-m", browser.__name__]


def played(home: Path) -> bool:
    if Path.home() != home:
        raise RuntimeError("install check requires its own empty home")
    return _homes(home) and _seats() and _tools(home) and _brain(home)


def holds() -> bool:
    with TemporaryDirectory() as folder:
        result = subprocess.run(
            [sys.executable, "-c", PLAY],
            cwd=ROOT,
            env=environment(Path(folder)),
            capture_output=True,
            timeout=60,
        )
    return result.returncode == 0


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
