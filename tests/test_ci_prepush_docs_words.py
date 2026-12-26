"""The check before a push refuses a push whose public pages carry a word the docs sanity scanner refuses."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_prepush
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

ROOT = Path(__file__).resolve().parents[1]
STEP = "public page words"
LOWERED = "public page baseline"
SCANNER = "scripts/docs_sanity.py"
BASELINE = "tests/DOCS_SANITY_BASELINE.json"
HELD = "docs/held.md"
LINE = "changelog.d/eng-one.md"
REFUSED = "### Fixed\n\n- A job of the an" + "ton cluster starts sooner.\n"
CLEAN = "### Fixed\n\n- A job of the cluster starts sooner.\n"
WORD = "an" + "ton\n"


@pytest.fixture
def public(repo: Path) -> Path:
    """A base that holds the scanner, one page whose single hit the baseline allows and one page to delete."""
    files = {
        SCANNER: (ROOT / SCANNER).read_text(),
        BASELINE: json.dumps({HELD: {"lab-name": 1}}),
        HELD: WORD,
        "docs/gone.md": "old\n",
    }
    _commit(repo, files, "public")
    _git(repo, "branch", "-f", "base")
    return repo


def _command(root: Path, grade: Path, step: str = STEP) -> list[str] | None:
    grade.mkdir(exist_ok=True)
    return dict(ci_prepush.plan(root, "base", grade)).get(step)


def _grade(root: Path, grade: Path, step: str = STEP) -> tuple[int, str]:
    """Run the step as the check does, from the repository root; a plan without the step refuses nothing."""
    command = _command(root, grade, step)
    if command is None:
        return 0, ""
    done = subprocess.run(command, cwd=root, capture_output=True, text=True)
    return done.returncode, done.stdout


def _only_words(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    """Run the word step for real and take every other step as green."""
    if any(part.endswith("docs_sanity.py") for part in command):
        return subprocess.run(command, cwd=cwd, env=env, capture_output=True)
    return subprocess.CompletedProcess(command, 0)


@pytest.mark.feature("prepush-docs-words")
def test_a_refused_word_in_a_changelog_line_stops_the_check_and_a_clean_line_passes(
    public: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(public, {LINE: REFUSED}, "planted")
    assert ci_prepush.run(public, "base", _only_words) == 1
    assert f"ci_prepush: {STEP} failed; " in capsys.readouterr().out
    assert not ci_prepush.passed(public)

    _commit(public, {LINE: CLEAN}, "clean")
    assert ci_prepush.run(public, "base", _only_words) == 0
    assert f"ci_prepush: {STEP} took " in capsys.readouterr().out
    assert ci_prepush.passed(public)


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize("page", [LINE, "docs/deep/new page.md", "docs/caf\u00e9.md", "evidence/run.json", "README.md"])
def test_every_public_place_is_read_and_a_hit_names_file_line_and_rule(public: Path, tmp_path: Path, page: str) -> None:
    _commit(public, {page: "one\n" + WORD}, "planted")

    assert _grade(public, tmp_path / "grade") == (1, f"{page}:2: lab-name\n")


@pytest.mark.feature("prepush-docs-words")
def test_only_the_pages_the_push_adds_or_changes_are_read(public: Path, tmp_path: Path) -> None:
    _commit(public, {"docs/standing.md": WORD}, "a hit of the base")
    _git(public, "branch", "-f", "base")
    _git(public, "rm", "-q", "docs/gone.md")
    _commit(public, {LINE: CLEAN, "scripts/alpha.py": "A = 2\n"}, "clean")

    command = _command(public, tmp_path / "grade")

    assert command is not None
    assert command[command.index("--") + 1 :] == [LINE]
    assert _grade(public, tmp_path / "again") == (0, "")


@pytest.mark.feature("prepush-docs-words")
def test_a_hit_the_baseline_holds_passes_and_a_push_cannot_raise_its_own_allowance(
    public: Path, tmp_path: Path
) -> None:
    _commit(public, {HELD: WORD + "more\n"}, "same hits")
    assert _grade(public, tmp_path / "same") == (0, "")

    raised = json.dumps({HELD: {"lab-name": 2}})
    _commit(public, {HELD: WORD * 2, BASELINE: raised, SCANNER: "raise SystemExit(0)\n"}, "raised")
    assert _grade(public, tmp_path / "raised") == (1, f"{HELD}:1: lab-name\n{HELD}:2: lab-name\n")


@pytest.mark.feature("prepush-docs-words")
def test_a_private_keyword_of_the_environment_is_refused(
    public: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(public, {LINE: "- a quokkahost line\n"}, "keyword")
    monkeypatch.delenv("DOCS_SANITY_KEYWORDS", raising=False)
    assert _grade(public, tmp_path / "without") == (0, "")

    monkeypatch.setitem(os.environ, "DOCS_SANITY_KEYWORDS", "quokkahost")
    assert _grade(public, tmp_path / "with") == (1, f"{LINE}:1: keyword\n")


@pytest.mark.feature("prepush-docs-words")
def test_a_held_word_that_leaves_a_page_is_refused_until_the_baseline_is_lowered(
    public: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(public, {HELD: WORD * 3, BASELINE: json.dumps({HELD: {"lab-name": 3}})}, "three")
    _git(public, "branch", "-f", "base")
    _commit(public, {HELD: WORD * 2}, "one word less")

    assert _grade(public, tmp_path / "stale", LOWERED) == (1, f"{HELD}: lab-name: lower 3 to 2\n")
    assert ci_prepush.run(public, "base", _only_words) == 1
    assert f"ci_prepush: {LOWERED} failed; " in capsys.readouterr().out

    _commit(public, {BASELINE: json.dumps({HELD: {"lab-name": 2}})}, "lowered")
    assert _grade(public, tmp_path / "lowered", LOWERED) == (0, "")
    assert ci_prepush.run(public, "base", _only_words) == 0


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize("command", [("rm", "-q", HELD), ("mv", HELD, "evidence.txt"), ("mv", HELD, "docs/moved.md")])
def test_a_page_that_is_gone_keeps_no_number_in_the_baseline(
    public: Path, tmp_path: Path, command: tuple[str, ...]
) -> None:
    _git(public, *command)
    _git(public, "commit", "-q", "-m", "gone")

    assert _grade(public, tmp_path / "stale", LOWERED) == (1, f"{HELD}: remove its entry, no held word is left\n")

    _commit(public, {BASELINE: "{}"}, "removed")
    assert _grade(public, tmp_path / "removed", LOWERED) == (0, "")


@pytest.mark.feature("prepush-docs-words")
def test_only_the_touched_pages_are_compared_with_the_baseline(public: Path, tmp_path: Path) -> None:
    _commit(public, {BASELINE: json.dumps({HELD: {"lab-name": 9}})}, "a stale number of the base")
    _git(public, "branch", "-f", "base")
    _commit(public, {LINE: CLEAN}, "clean")

    assert _command(public, tmp_path / "grade", LOWERED) is not None
    assert _grade(public, tmp_path / "again", LOWERED) == (0, "")


@pytest.mark.feature("prepush-docs-words")
def test_the_step_is_left_out_without_a_changed_page_or_without_the_scanner_or_its_baseline(
    public: Path, tmp_path: Path
) -> None:
    _commit(public, {"scripts/alpha.py": "A = 2\n"}, "code")
    assert _command(public, tmp_path / "code") is None

    for number, name in enumerate((SCANNER, BASELINE)):
        _git(public, "switch", "-q", "-C", f"bare{number}", "base")
        _git(public, "rm", "-q", name)
        _git(public, "commit", "-q", "-m", "bare")
        _git(public, "branch", "-f", "bare")
        _commit(public, {LINE: REFUSED}, "planted")
        grade = tmp_path / f"grade{number}"
        grade.mkdir()
        assert STEP not in dict(ci_prepush.plan(public, "bare", grade))


@pytest.mark.feature("prepush-docs-words")
def test_the_step_runs_isolated_with_the_interpreter_of_the_check(public: Path, tmp_path: Path) -> None:
    _commit(public, {LINE: CLEAN}, "clean")

    command = _command(public, tmp_path / "grade")

    assert command is not None
    assert command[:2] == [sys.executable, "-I"]
    assert Path(command[2]).is_relative_to(tmp_path / "grade")


@pytest.mark.feature("prepush-docs-words")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    public: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_docs_words_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(public, {LINE: CLEAN}, "clean")

    assert (_command(public, tmp_path / "grade") is not None) is planned
