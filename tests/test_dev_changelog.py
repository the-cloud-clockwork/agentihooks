import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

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


def _git_calls(repo: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    started: list[object] = []
    popen = subprocess.Popen

    def counted(command: list[str], *args: Any, **options: Any) -> Any:
        started.append(command)
        return popen(command, *args, **options)

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "Popen", counted)
        dc.build_entries(repo, dev_ref="dev", days=365)
    return len(started)


@pytest.mark.feature("dev-log-page")
def test_the_number_of_git_calls_does_not_grow_with_commits_notes_or_tags(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, "Start", "2026-12-01T09:00:00Z", "a.txt")
    calls: list[int] = []
    for number in range(4):
        noted = _commit(
            repo, f"Note {number}", f"2026-12-01T1{number}:00:00Z", f"changelog.d/{number}.md", f"- {number}\n"
        )
        _promote(repo, noted, f"v1.0.{number}", "2026-12-02T09:00:00Z")
        calls.append(_git_calls(repo, monkeypatch))
    assert calls[0] > 0
    assert calls == [calls[0]] * 4


@pytest.mark.feature("dev-log-page")
def test_a_commit_shows_the_first_note_it_added_and_no_note_it_only_edited(repo: Path) -> None:
    _git(repo, "config", "log.diffMerges", "first-parent")
    root = _commit(repo, "Root", "2026-12-01T09:00:00Z", "changelog.d/root.md", "- Root.\n")
    (repo / "changelog.d" / "b.md").write_text("### Added\n\n- Second by path.\n")
    _git(repo, "add", "changelog.d/b.md")
    two = _commit(repo, "Two", "2026-12-01T10:00:00Z", "changelog.d/a.md", "### Fixed\n\n- Größe — first.\n")
    edited = _commit(repo, "Edit", "2026-12-01T11:00:00Z", "changelog.d/a.md", "### Fixed\n\n- Edited.\n")
    _git(repo, "mv", "changelog.d/b.md", "changelog.d/c.md")
    renamed = _commit(repo, "Rename", "2026-12-01T12:00:00Z", "z.txt")
    _git(repo, "checkout", "-q", "-b", "side")
    side = _commit(repo, "Side", "2026-12-01T13:00:00Z", "changelog.d/side.md", "- Side.\n")
    dropped = _commit(repo, "Drop", "2026-12-01T14:00:00Z", "z.txt", "dropped\n")
    _git(repo, "rm", "-q", "changelog.d/side.md")
    removed = _commit(repo, "Remove", "2026-12-01T15:00:00Z", "z.txt", "removed\n")
    _git(repo, "checkout", "-q", "dev")
    main = _commit(repo, "Main", "2026-12-01T16:00:00Z", "m.txt")
    when = {"GIT_AUTHOR_DATE": "2026-12-01T17:00:00Z", "GIT_COMMITTER_DATE": "2026-12-01T17:00:00Z"}
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge", "side", env={**os.environ, **when})
    merge = _git(repo, "rev-parse", "HEAD")

    notes = {entry.sha: entry.fragment for entry in dc.build_entries(repo, dev_ref="dev", days=365)}

    assert notes == {
        root: None,
        two: dc.Fragment("Fixed", "- Größe — first."),
        edited: None,
        renamed: dc.Fragment("Added", "- Second by path."),
        side: dc.Fragment("", "- Side."),
        dropped: None,
        removed: None,
        main: None,
        merge: None,
    }


@pytest.mark.feature("dev-log-page")
def test_an_annotated_tag_is_read_through_its_commit_and_other_tags_are_left_out(repo: Path) -> None:
    first = _commit(repo, "First", "2026-12-01T10:00:00Z", "a.txt")
    second = _commit(repo, "Second", "2026-12-01T11:00:00Z", "b.txt")
    _promote(repo, first, "promoted", "2026-12-03T09:00:00Z")
    _git(repo, "tag", "-a", "-m", "Release notes", "v1.0.0", "promoted")
    _git(repo, "update-ref", "refs/tags/v0.9.0", second)
    _promote(repo, second, "v2.0.0-rc1", "2026-12-04T09:00:00Z")

    released = {entry.sha: entry.release for entry in dc.build_entries(repo, dev_ref="dev", days=365)}

    assert released == {first: "v1.0.0 (2026-12-03)", second: None}


def _entry(when: str, title: str, fragment: dc.Fragment | None = None, release: str | None = None) -> dc.Entry:
    return dc.Entry("0123456789abcdef", datetime.fromisoformat(when), title, fragment, release)


@pytest.mark.feature("dev-log-page")
def test_an_entry_shows_its_time_title_link_note_and_release() -> None:
    link = "[`0123456789ab`](https://github.com/o/r/commit/0123456789abcdef)"
    released = _entry("2026-12-02T00:30:00+01:00", "Plain", release="v1.0.0 (2026-12-02)")
    assert dc.render_entry(released, "o/r") == f"- **23:30 UTC** — Plain — {link} — v1.0.0 (2026-12-02)"
    noted = _entry("2026-12-02T10:05:00+00:00", "Noted", dc.Fragment("Fixed", "- One - two.\n\n- Three."))
    assert dc.render_entry(noted, "o/r") == (
        f"- **10:05 UTC** — Noted — {link} — **Unreleased**<br>\n  **Fixed:** One - two.<br>\n<br>\n  Three."
    )
    unlabelled = _entry("2026-12-02T10:05:00+00:00", "Bare", dc.Fragment("", "Only text."))
    assert dc.render_entry(unlabelled, "o/r").endswith("**Unreleased**<br>\n  Only text.")


@pytest.mark.feature("dev-log-page")
def test_the_page_lists_unreleased_entries_first_then_every_day_once() -> None:
    entries = [
        _entry("2026-12-03T00:30:00+01:00", "Newest"),
        _entry("2026-12-02T09:00:00+00:00", "Same day", release="v1.0.0 (2026-12-02)"),
        _entry("2026-12-01T09:00:00+00:00", "Older", release="v1.0.0 (2026-12-02)"),
    ]
    newest, same_day, older = (dc.render_entry(entry, "o/r") for entry in entries)
    head = (
        "---\ntitle: Dev Log\nnav_order: 2\npermalink: /devlog/\n---\n\n# Dev Log\n\n"
        "Every commit on `dev`, newest first, for the last 7 days. Updated by CI after every push to `dev`.\n\n"
    )
    assert dc.render_page(entries, "o/r", 7) == (
        f"{head}## Unreleased\n\n{newest}\n\n## History\n\n"
        f"### 2026-12-02\n\n{newest}\n{same_day}\n### 2026-12-01\n\n{older}\n"
    )
    assert dc.render_page(entries[2:], "o/r", 7) == f"{head}## History\n\n### 2026-12-01\n\n{older}\n"
    assert dc.render_page([], "o/r", 7) == f"{head}## History\n\nNo commits in this window.\n"


@pytest.mark.feature("dev-log-page")
def test_the_command_writes_the_page_of_the_named_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[Path, str, int]] = []
    entries = [_entry("2026-12-02T09:00:00+00:00", "Only")]

    def build(root: Path, dev_ref: str, days: int) -> list[dc.Entry]:
        asked.append((root, dev_ref, days))
        return entries

    monkeypatch.setattr(dc, "build_entries", build)
    out = tmp_path / "docs" / "new" / "devlog.md"
    named = ["--git-root", str(tmp_path), "--dev-ref", "dev", "--days", "7"]
    assert dc.main(["--repository", "o/r", "--out", str(out), *named]) == 0
    assert out.read_text() == dc.render_page(entries, "o/r", 7)
    assert dc.main(["--repository", "o/r", "--out", str(out)]) == 0
    assert out.read_text() == dc.render_page(entries, "o/r", 31)
    assert asked == [(tmp_path, "dev", 7), (Path("."), "origin/dev", 31)]


@pytest.mark.feature("dev-log-page")
@pytest.mark.parametrize("arguments", [["--repository", "o/r"], ["--out", "devlog.md"]])
def test_the_command_needs_a_repository_and_a_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arguments: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dc, "build_entries", lambda root, dev_ref, days: [])
    with pytest.raises(SystemExit) as refused:
        dc.main(arguments)
    assert refused.value.code == 2
