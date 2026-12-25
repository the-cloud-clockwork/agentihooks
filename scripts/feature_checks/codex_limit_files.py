"""Live check that the installed Codex doctor compares project_doc_max_bytes with repository instruction files and never
with the global AGENTS.md, over a throwaway Codex home and repository."""

import contextlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

GLOBAL_SIZE = 54321
LIMIT = 1000


def named() -> bool:
    """Whether a long global file is no finding, repository files over the limit together are, and one within is not."""
    from scripts.targets.codex_target import CodexAdapter

    def printed(cwd: Path) -> str:
        said = io.StringIO()
        with contextlib.chdir(cwd), contextlib.redirect_stdout(said):
            CodexAdapter().doctor()
        return said.getvalue()

    with TemporaryDirectory() as folder:
        home, repo = Path(folder, "home"), Path(folder, "repo")
        home.mkdir()
        (home / "config.toml").write_text(f"project_doc_max_bytes = {LIMIT}\n")
        (home / "AGENTS.md").write_text("g" * GLOBAL_SIZE)
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        for directory in (repo, repo / "sub"):
            (directory / "AGENTS.md").write_text("r" * 600)
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}):
            within, over = printed(repo), printed(repo / "sub")
    return (
        str(GLOBAL_SIZE) not in within + over
        and f"[OK] repository instruction files 600B <= project_doc_max_bytes {LIMIT}" in within
        and f"[!!] repository instruction files 1200B > project_doc_max_bytes {LIMIT}" in over
    )
