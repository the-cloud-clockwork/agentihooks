"""Live check that the installed Codex doctor compares project_doc_max_bytes with repository instruction files and never
with the global AGENTS.md, over a throwaway Codex home and repository."""

import contextlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

GLOBAL_SIZE = 54321
LIMIT = {"project_doc_max_bytes": 1000}


def named() -> bool:
    """Whether a long global file is no finding, repository files over the limit together are, and one within is not."""
    from scripts.targets import codex_target

    with TemporaryDirectory() as folder:
        home, repo = Path(folder, "home"), Path(folder, "repo")
        home.mkdir()
        (home / "config.toml").write_text("project_doc_max_bytes = 1000\n")
        (home / "AGENTS.md").write_text("g" * GLOBAL_SIZE)
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        for directory in (repo, repo / "sub"):
            (directory / "AGENTS.md").write_text("r" * 600)
        printed = io.StringIO()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}), contextlib.redirect_stdout(printed):
            codex_target.CodexAdapter().doctor()
        over = codex_target.repository_limit(repo / "sub", LIMIT)
        within = codex_target.repository_limit(repo, LIMIT)
    return (
        str(GLOBAL_SIZE) not in printed.getvalue()
        and over is not None
        and not over[0]
        and within is not None
        and within[0]
    )
