import os
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import global_disclosure_install

sys.exit(not global_disclosure_install.played(Path(sys.argv[1])))
"""
KERNEL = "GLOBAL INSTALL KERNEL"
ROLE = "GLOBAL INSTALL ROLE"
PATH_RULE = "GLOBAL INSTALL PATH BODY"
ALWAYS_RULE = "GLOBAL INSTALL ALWAYS BODY"
MANIFESTO = "GLOBAL INSTALL WHOLE MANIFESTO"
ABOVE = "# Operator opening\n\n"
BELOW = "\nOperator tail é\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def played(home: Path) -> bool:
    from scripts.profiles import native
    from scripts.targets import get_adapter
    from scripts.targets._common import _install_module
    from scripts.targets.codex_target import CodexAdapter

    install = _install_module()
    if Path.home() != home or not install.STATE_JSON.is_relative_to(home):
        raise RuntimeError("global install check requires its own empty home")
    bundle = home / "bundle"
    profile = bundle / "profiles" / "default"
    rules = bundle / ".claude" / "rules"
    _write(profile / "profile.yml", "name: default\ndisclosure: on\n")
    _write(profile / "CLAUDE.md", ROLE)
    _write(bundle / ".claude" / "CLAUDE.md", "# Deferred introduction\n\nDEFERRED INTRODUCTION BODY\n")
    _write(bundle / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md", "# Whole policy\n\n" + MANIFESTO)
    _write(rules / "python-files.md", '---\npaths: ["**/*.py"]\n---\n' + PATH_RULE)
    _write(rules / "always.md", "---\ndescription: Deferred always rule\n---\n" + ALWAYS_RULE)
    _write(bundle / "doctrine.yaml", f"version: 1\nkernel:\n  install-floor: {{text: {KERNEL}}}\n")
    dirs = [("default", profile)]
    with (
        patch.object(install, "_get_bundle_path", return_value=bundle),
        patch.object(install, "PACKAGE_FEATURES_DIR", home / "package"),
    ):
        for target in ("claude", "codex"):
            adapter = get_adapter(target)
            adapter.home().mkdir(parents=True, exist_ok=True)
            persona = adapter.home() / ("CLAUDE.md" if target == "claude" else "AGENTS.md")
            for attempt in range(2):
                wrapped = native.installer(adapter, dirs)
                if not isinstance(wrapped, native.Disclosed):
                    return False
                wrapped.install_features("rules", [("bundle rules", rules)], lambda path: path.suffix == ".md")
                wrapped.install_persona(dirs, ["default"], bundle)
                text = persona.read_text()
                if (
                    KERNEL not in text
                    or ROLE not in text
                    or any(body in text for body in (MANIFESTO, ALWAYS_RULE, "DEFERRED INTRODUCTION BODY"))
                ):
                    return False
                if attempt == 0:
                    persona.write_text(ABOVE + text + BELOW)
                elif not text.startswith(ABOVE) or not text.endswith(BELOW):
                    return False
            if target == "claude":
                installed = list((adapter.home() / "rules").glob("*.md"))
                if (
                    len(installed) != 1
                    or PATH_RULE not in installed[0].read_text()
                    or "paths:" not in installed[0].read_text()
                    or installed[0].is_symlink()
                    or PATH_RULE in text
                ):
                    return False
            elif len(persona.read_bytes()) >= 32_768 or "project_doc_max_bytes" in tomllib.loads(
                (adapter.home() / "config.toml").read_text()
            ):
                return False

        codex = CodexAdapter()
        header, footer = codex.markers
        managed = f"{header}\n{KERNEL}\n{footer}\n"
        tail = "é" * ((32_767 - len(managed.encode())) // 2)
        tail += "x" * (32_767 - len((managed + tail).encode()))
        persona.write_text(managed + tail)
        codex.write_instructions(managed, ["default"], disclosed=True)
        if len(persona.read_bytes()) != 32_767 or not persona.read_text().endswith(tail):
            return False
        persona.write_text(persona.read_text() + "x")
        config = codex.home() / "config.toml"
        before = persona.read_bytes(), config.read_bytes()
        try:
            codex.write_instructions(managed, ["default"], disclosed=True)
        except ValueError:
            return (persona.read_bytes(), config.read_bytes()) == before
        return False


def read() -> bool:
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        done = subprocess.run(
            [sys.executable, "-c", PLAY, str(home)],
            cwd=ROOT,
            env={
                "HOME": str(home),
                "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
                "CLAUDE_CONFIG_DIR": str(home / ".claude"),
                "CODEX_HOME": str(home / ".codex"),
                "PATH": os.defpath,
            },
            capture_output=True,
            timeout=60,
        )
    return done.returncode == 0
