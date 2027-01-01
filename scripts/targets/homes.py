"""The folders the targets install into.

Every test of the suite resolves them, so a module level edit here reruns every test in the full gate.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType


def codex_home(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve CODEX_HOME (first entry when the env var is a comma list)."""
    env = os.environ if environ is None else environ
    raw = env.get("CODEX_HOME", "").split(",")[0].strip()
    return Path(raw).expanduser() if raw else Path(env.get("HOME") or Path.home()) / ".codex"


def copilot_home() -> Path:
    """Resolve COPILOT_HOME (first entry when the env var is a comma list)."""
    raw = os.environ.get("COPILOT_HOME", "").split(",")[0].strip()
    return Path(raw).expanduser() if raw else Path.home() / ".copilot"


def agents_skills_home() -> Path:
    """User-scope skills dir of the open agent-skills standard.

    Not under any single CLI's config home — codex and copilot both read it.
    """
    return Path.home() / ".agents" / "skills"


def install_module() -> ModuleType:
    """The live installer module, whichever identity it was imported under.

    Three exist: ``install`` (tests put scripts/ on sys.path), ``scripts.install``
    (the console entry point), and ``__main__`` (``python scripts/install.py``).
    Importing a fresh copy instead of reusing the running one would give the
    targets a second, disconnected set of globals.
    """
    mod = sys.modules.get("install") or sys.modules.get("scripts.install")
    if mod is None:
        main_mod = sys.modules.get("__main__")
        if main_mod is not None and (getattr(main_mod, "__file__", None) or "").endswith("install.py"):
            return main_mod
        from scripts import install as mod
    return mod


def copilot_env_file() -> Path:
    return Path(install_module().AGENTIHOOKS_STATE_DIR) / "copilot.env"
