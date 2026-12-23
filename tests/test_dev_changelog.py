import os
import subprocess
from pathlib import Path

import pytest

from scripts import dev_changelog as dc

pytestmark = pytest.mark.unit


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var, value in {
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@x",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@x",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }.items():
        monkeypatch.setenv(var, value)
    _git(tmp_path, "init", "-q", "-b", "dev")
    return tmp_path


def _commit(repo: Path, subject: str, when: str, path: str, text: str = "") -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text or subject + "\n")
    _git(repo, "add", path)
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    _git(repo, "commit", "-q", "-m", subject, env=env)
    return _git(repo, "rev-parse", "HEAD")


def _promote(repo: Path, graded: str, tag: str, when: str) -> None:
    tree = _git(repo, "rev-parse", f"{graded}^{{tree}}")
    message = f"Promote green dev to main\n\nGraded dev revision: {graded}\n\nTests: x"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    sha = _git(repo, "commit-tree", tree, "-p", graded, "-m", message, env=env)
    _git(repo, "update-ref", f"refs/tags/{tag}", sha)


@pytest.mark.feature("dev-log-page")
def test_build_entries_orders_newest_first_strips_titles_and_marks_releases(repo: Path) -> None:
    first = _commit(repo, "Do the first thing; refs #11", "2026-12-01T10:00:00Z", "a.txt")
    second = _commit(
        repo,
        "Add the note",
        "2026-12-01T11:00:00Z",
        "changelog.d/second.md",
        "### Fixed\n\n- Fix the thing.\n",
    )
    third = _commit(repo, "Do the third thing; task slug, closes #12", "2026-12-01T12:00:00Z", "c.txt")
    _promote(repo, second, "v1.0.0", "2026-12-02T09:00:00Z")

    entries = dc.build_entries(repo, dev_ref="dev", days=365)

    assert [entry.sha for entry in entries] == [third, second, first]
    assert entries[0].title == "Do the third thing"
    assert entries[0].release is None
    assert entries[1].title == "Add the note"
    assert entries[1].fragment == dc.Fragment("Fixed", "- Fix the thing.")
    assert entries[1].release == "v1.0.0 (2026-12-02)"
    assert entries[2].title == "Do the first thing"
    assert entries[2].release == "v1.0.0 (2026-12-02)"
