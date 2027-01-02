"""Live check that the push check plans the FastMCP rules and the memory room rule of agentihooks for agentihooks
alone, and not for another project that holds scripts of the same names."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

RULES = ("fastmcp_lint", "ci_memory_room")


def planned(project: str) -> list[str]:
    """The rules the push check plans for a repository of ``project`` that holds a script of each name."""
    from scripts import ci_prepush

    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        (root / "scripts").mkdir(parents=True)
        for rule in RULES:
            (root / f"scripts/{rule}.py").touch()
        (root / "pyproject.toml").write_text(f'[project]\nname = "{project}"\n')
        for words in (["init", "-q", "-b", "base"], ["add", "."], ["commit", "-q", "-m", "probe"]):
            subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)
        commands = [command[1:3] for _, command in ci_prepush.plan(root, "base", Path(folder))]
    return [rule for rule in RULES if ["-m", f"scripts.{rule}"] in commands]


def own_only() -> bool:
    """Whether agentihooks is held to both rules and another project to neither."""
    return planned("agentihooks") == list(RULES) and not planned("another")
