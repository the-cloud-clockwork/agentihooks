"""Live check that the push check plans the FastMCP rules of agentihooks for agentihooks alone, and not for another
project that holds a script of the same name."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

RULES = ["-m", "scripts.fastmcp_lint", "--root"]


def planned(project: str) -> bool:
    """Whether the push check plans the FastMCP rules for a repository of ``project`` that holds a script of their
    name."""
    from scripts import ci_prepush

    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        (root / "scripts").mkdir(parents=True)
        (root / "scripts/fastmcp_lint.py").touch()
        (root / "pyproject.toml").write_text(f'[project]\nname = "{project}"\n')
        for words in (["init", "-q", "-b", "base"], ["add", "."], ["commit", "-q", "-m", "probe"]):
            subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)
        return any(command[1:4] == RULES for _, command in ci_prepush.plan(root, "base", Path(folder)))


def own_only() -> bool:
    """Whether agentihooks is held to its FastMCP rules and another project is not."""
    return planned("agentihooks") and not planned("another")
