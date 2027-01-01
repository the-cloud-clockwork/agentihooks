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
from scripts.feature_checks.codex_compiled_limit import installed
sys.exit(0 if installed(Path(sys.argv[1])) else 1)
"""
KERNEL = "Keep the Codex start document within its default limit."
ROLE = "Prove the compiled Codex home."


def installed(home: Path) -> bool:
    from scripts.profiles import native
    from scripts.targets import get_adapter
    from scripts.targets._common import install_module

    install = install_module()
    if Path.home() != home or not install.STATE_JSON.is_relative_to(home):
        raise RuntimeError("compiled Codex check requires an isolated home")
    bundle = home / "bundle"
    profiles = bundle / "profiles"
    files = {
        "profiles/default/profile.yml": "name: default\ndisclosure: on\n",
        "profiles/default/CLAUDE.md": ROLE,
        "profiles/probe/profile.yml": "name: probe\n",
        "profiles/probe/CLAUDE.md": "Read the installed Codex configuration.",
        ".claude/CLAUDE.md": "# Deferred introduction\n\n" + "Deferred policy. " * 4096,
        "doctrine.yaml": f"version: 1\nkernel:\n  codex-floor: {{text: {KERNEL}}}\n",
    }
    for name, text in files.items():
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    chain = ["default", "probe"]
    dirs = [(name, profiles / name) for name in chain]
    with (
        patch.object(install, "_get_bundle_path", return_value=bundle),
        patch.object(install, "PACKAGE_FEATURES_DIR", home / "package"),
    ):
        adapter = get_adapter("codex")
        adapter.home().mkdir(parents=True, exist_ok=True)
        wrapped = native.installer(adapter, dirs)
        if not isinstance(wrapped, native.Disclosed):
            return False
        wrapped.install_persona(dirs, chain, bundle)
        document = (adapter.home() / "AGENTS.md").read_bytes()
        config = tomllib.loads((adapter.home() / "config.toml").read_text())
    return (
        0 < len(document) <= 32768
        and KERNEL.encode() in document
        and ROLE.encode() in document
        and b"Deferred policy." not in document
        and "project_doc_max_bytes" not in config
    )


def holds() -> bool:
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        result = subprocess.run(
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
    return result.returncode == 0
