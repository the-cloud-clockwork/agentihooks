import os
import subprocess
import sys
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
    from hooks.lifecycle import reinstall
    from scripts.profiles import render
    from scripts.targets._common import install_module

    install = install_module()
    if not install.STATE_JSON.is_relative_to(home):
        raise RuntimeError("install check requires its own empty home")
    bundle = home / "bundle"
    source = bundle / "profiles" / "install-check" / "CLAUDE.md"
    _write(source.with_name("profile.yml"), "name: install-check\notel:\n  agent_class: engineer\n")
    _write(source, "INSTALL CHECK BEFORE\n")
    _git(bundle, "init", "-q")
    _commit(bundle)
    install._save_state({"bundle": {"path": str(bundle)}})

    def command(python: str, root: Path, name: str, *args: str) -> bool:
        if name == "refresh-rules" or (name == "init" and "--defer-profile-render" not in args):
            render.rerender("claude")
        return True

    with (
        patch.object(install, "_detect_venv", return_value=Path(sys.executable)),
        patch.object(install, "_python_can_import_hooks", return_value=True),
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
            with patch.object(reinstall, "_install", command):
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
        if reinstall._acts_on(bundle, old, _commit(bundle)):
            return False
    old = _git(bundle, "rev-parse", "HEAD")
    _write(source, "INSTALL CHECK RUNTIME\n")
    return reinstall._acts_on(bundle, old, _commit(bundle))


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
    expected = ["brain_feed"]
    with patch.object(brain_server, "_answer", return_value=expected) as asked:
        with brain_server.install_answers():
            if any(brain_server.proxied(entry, {}, home) != expected for _ in range(2)):
                return False
            if int(asked.call_count) != 1:
                return False
            with patch.object(brain_server.brain_binding, "current", return_value={"mcp": "https://other.invalid/mcp"}):
                if brain_server.proxied(entry, {}, home) != expected or int(asked.call_count) != 2:
                    return False
        with brain_server.install_answers():
            return brain_server.proxied(entry, {}, home) == expected and int(asked.call_count) == 3


def played(home: Path) -> bool:
    if Path.home() != home:
        raise RuntimeError("install check requires its own empty home")
    return _homes(home) and _brain(home)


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
