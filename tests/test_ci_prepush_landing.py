import json
from pathlib import Path

import pytest

from scripts import ci_prepush, feature_map
from tests.test_ci_prepush import _commit, _git, _Runner, repo

pytestmark = pytest.mark.unit

__all__ = ["repo"]
LINES = [f"L{number} = {number}\n" for number in range(20)]
COMMENTS = "scripts/no_comments.py"
REGISTRY = "tests/COMMENT_FREE_PATHS.json"
SIZES, NOTES, ENTRIES = "size_limits.py", "ci_changelog_fragments.py", "--changed"
REUSED = [SIZES, "no_comments.py", NOTES, ENTRIES]
ENTRY = feature_map.entry_path(Path("feature-map.json"), "mine").as_posix()


@pytest.fixture
def green(repo: Path, tmp_path: Path) -> tuple[Path, Path]:
    """A work branch whose head passed the full check on dev, and a second clone that can move dev."""
    origin, other = tmp_path / "origin.git", tmp_path / "other"
    _commit(
        repo,
        {
            "scripts/size_limits.py": "OPTION = '--files'\n",
            COMMENTS: "G = 1\n",
            REGISTRY: "[]\n",
            "scripts/long.py": "".join(LINES),
        },
        "graders",
    )
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", "dev")
    _git(tmp_path, "clone", "-q", "-b", "dev", str(origin), str(other))
    _git(other, "config", "user.email", "t@example.com")
    _git(other, "config", "user.name", "t")
    _git(repo, "checkout", "-q", "-b", "work")
    return repo, other


def _checked(repo: Path) -> None:
    assert ci_prepush.run(repo, ci_prepush.BASE, _Runner()) == 0


def _rebased(repo: Path, other: Path) -> list[list[str]]:
    """Land the other clone's commits on dev, rebase the work branch on it and return the commands its check runs."""
    _git(other, "push", "-q", "origin", "HEAD:dev")
    _git(repo, "fetch", "-q", "origin", "dev")
    _git(repo, "rebase", "-q", "origin/dev")
    runner = _Runner()
    assert ci_prepush.run(repo, ci_prepush.BASE, runner, landing=True) == 0
    assert ci_prepush.passed(repo)
    return [command for command, _, _ in runner.calls]


def _named(commands: list[list[str]], script: str) -> list[str] | None:
    return next((command for command in commands if any(part.endswith(script) for part in command)), None)


def _sized(commands: list[list[str]]) -> list[str]:
    size = _named(commands, "size_limits.py")
    assert size
    return size[size.index("--files") + 1 :]


def _reusable(commands: list[list[str]]) -> list[str]:
    """Name the stages a clean rebase may leave out that these commands still run."""
    return [stage for stage in REUSED if _named(commands, stage)]


@pytest.fixture
def pushed(green: tuple[Path, Path]) -> tuple[Path, Path]:
    """The two clones once the branch's module, test, change note and feature map entry passed the full check."""
    repo, other = green
    _commit(
        other,
        {
            f"scripts/{NOTES}": "G = 1\n",
            "changelog.d/README.md": "Notes.\n",
            "feature-map.json": '{"features": [], "fragments": true}\n',
            "scripts/feature_map.py": "G = 1\n",
            "scripts/locked_tests.py": "G = 1\n",
            "scripts/live.sh": "true\n",
        },
        "map and notes",
    )
    _git(other, "push", "-q", "origin", "HEAD:dev")
    _git(repo, "fetch", "-q", "origin", "dev")
    _git(repo, "rebase", "-q", "origin/dev")
    entry = {"id": "mine", "tests": ["tests/test_beta.py::test_b"], "live_check": ["bash", "scripts/live.sh"]}
    _commit(
        repo,
        {
            "scripts/alpha.py": "A = 3\n",
            "scripts/long.py": "".join(["MINE = 1\n", *LINES]),
            "tests/test_mine.py": "M = 1\n",
            "changelog.d/work.md": "### Changed\n\n- Mine.\n",
            ENTRY: json.dumps(entry),
        },
        "mine",
    )
    _checked(repo)
    return repo, other


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_clean_rebase_leaves_out_the_stages_dev_cannot_have_changed(
    pushed: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, other = pushed
    theirs = {"scripts/beta.py": "B = 3\n", "notes a.md": "n\n", "changelog.d/theirs.md": "### Added\n\n- Theirs.\n"}
    _commit(other, {**theirs, "feature-map.d/theirs.json": "{}\n"}, "theirs")

    commands = _rebased(repo, other)

    assert _reusable(commands) == []
    assert [command[3] for command in commands if command[2] == "ruff"] == ["check", "format"]
    assert _named(commands, "scripts.feature_map") == commands[2]
    assert commands[-1][-2:] == ["tests/test_alpha.py", "tests/test_mine.py"]
    stood = "Python comments, changed feature entries, changelog fragments, size limits"
    assert f"ci_prepush: left out, green since the last check: {stood}\n" in capsys.readouterr().out


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_landing_check_runs_every_stage_once_dev_changed_a_pushed_file(
    pushed: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, other = pushed
    _commit(other, {"scripts/long.py": "".join([*LINES, "THEIRS = 1\n"])}, "theirs")

    assert _reusable(_rebased(repo, other)) == REUSED
    assert "left out" not in capsys.readouterr().out


@pytest.mark.feature("landing-checks-what-dev-moved")
@pytest.mark.parametrize(
    ("theirs", "stage"),
    [
        (f"scripts/{NOTES}", NOTES),
        ("scripts/feature_map.py", ENTRIES),
        ("scripts/locked_tests.py", ENTRIES),
        ("feature-map.json", ENTRIES),
        (".semgrep/features/rule.yml", ENTRIES),
        (".semgrep-incidents/rule.yml", ENTRIES),
        ("tests/test_beta.py", ENTRIES),
        ("scripts/live.sh", ENTRIES),
    ],
)
def test_a_landing_check_runs_a_stage_again_once_dev_changed_what_it_reads(
    pushed: tuple[Path, Path], theirs: str, stage: str
) -> None:
    repo, other = pushed
    _commit(other, {theirs: '{"features": [], "fragments": true, "retired": []}\n'}, "theirs")

    assert _reusable(_rebased(repo, other)) == [stage]


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_landing_check_reads_the_changed_entries_again_once_dev_removed_a_file(pushed: tuple[Path, Path]) -> None:
    repo, other = pushed
    _git(other, "rm", "-q", "scripts/beta.py")
    _git(other, "commit", "-qm", "theirs")

    assert _reusable(_rebased(repo, other)) == ["no_comments.py", ENTRIES]


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_landing_check_grades_the_change_note_again_once_the_branch_has_another_name(
    pushed: tuple[Path, Path],
) -> None:
    repo, other = pushed
    _git(repo, "branch", "-m", "renamed")
    _commit(other, {"scripts/beta.py": "B = 3\n"}, "theirs")

    assert _reusable(_rebased(repo, other)) == [NOTES]


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_check_on_no_branch_leaves_a_landing_nothing_to_reuse(pushed: tuple[Path, Path]) -> None:
    repo, other = pushed
    _git(repo, "checkout", "-q", "--detach")
    _checked(repo)
    _git(repo, "checkout", "-q", "work")
    _commit(other, {"scripts/beta.py": "B = 3\n"}, "theirs")

    assert _reusable(_rebased(repo, other)) == REUSED


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_check_whose_base_held_no_change_notes_leaves_a_landing_nothing_to_reuse(green: tuple[Path, Path]) -> None:
    repo, other = green
    _commit(other, {f"scripts/{NOTES}": "G = 1\n"}, "grader")
    _git(other, "push", "-q", "origin", "HEAD:dev")
    _git(repo, "fetch", "-q", "origin", "dev")
    _git(repo, "rebase", "-q", "origin/dev")
    _commit(repo, {"changelog.d/work.md": "Mine.\n"}, "mine")
    _checked(repo)
    _commit(other, {"changelog.d/README.md": "Notes.\n"}, "theirs")

    assert _reusable(_rebased(repo, other)) == [SIZES, "no_comments.py", NOTES]


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_the_second_landing_check_starts_from_the_first(green: tuple[Path, Path]) -> None:
    repo, other = green
    _commit(repo, {"scripts/long.py": "".join(["MINE = 1\n", *LINES])}, "mine")
    _checked(repo)
    _commit(other, {"scripts/long.py": "".join([*LINES, "THEIRS = 1\n"])}, "theirs")
    assert _named(_rebased(repo, other), "no_comments.py")
    _commit(other, {"hooks/guard.py": "K = 3\n"}, "theirs again")

    assert _named(_rebased(repo, other), "no_comments.py") is None


@pytest.mark.feature("landing-checks-what-dev-moved")
@pytest.mark.parametrize(
    "theirs",
    [
        {"scripts/size_limits.py": "OPTION = '--files'\nG = 2\n"},
        {"tests/SIZE_ALLOWLIST.json": "{}\n"},
        {COMMENTS: "G = 2\n"},
        {REGISTRY: '["scripts/beta.py"]\n'},
        {"scripts/ci_prepush/extra.py": "E = 1\n"},
    ],
)
def test_a_landing_check_grades_every_comment_once_a_grader_or_its_list_moved(
    green: tuple[Path, Path], theirs: dict[str, str]
) -> None:
    repo, other = green
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "mine")
    _checked(repo)
    _commit(other, theirs, "theirs")

    commands = _rebased(repo, other)

    assert _sized(commands) == ["scripts/alpha.py"]
    assert _named(commands, "no_comments.py")


@pytest.mark.feature("landing-checks-what-dev-moved")
@pytest.mark.parametrize("removed", [False, True])
def test_a_landing_check_grades_comments_when_dev_moved_a_file_the_branch_holds_or_removed_one(
    green: tuple[Path, Path], removed: bool
) -> None:
    repo, other = green
    _commit(repo, {"scripts/long.py": "".join(["MINE = 1\n", *LINES])}, "mine")
    _checked(repo)
    if removed:
        _git(other, "rm", "-q", "scripts/beta.py")
        _git(other, "commit", "-qm", "theirs")
    else:
        _commit(other, {"scripts/long.py": "".join([*LINES, "THEIRS = 1\n"])}, "theirs")

    assert _named(_rebased(repo, other), "no_comments.py")


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_branch_that_changes_the_lists_is_graded_on_the_entries_it_edits(green: tuple[Path, Path]) -> None:
    repo, other = green
    _commit(repo, {"tests/SIZE_ALLOWLIST.json": "{}\n", REGISTRY: '["scripts/beta.py"]\n'}, "mine")
    _checked(repo)
    _commit(other, {"scripts/beta.py": "B = 3\n"}, "theirs")

    commands = _rebased(repo, other)

    assert _sized(commands) == ["base", REGISTRY, "tests/SIZE_ALLOWLIST.json"]
    assert _named(commands, "no_comments.py")


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_landing_check_counts_the_branch_commits_dev_took_since_the_recorded_base(green: tuple[Path, Path]) -> None:
    repo, other = green
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "first")
    first = _git(repo, "rev-parse", "HEAD")
    _commit(repo, {"scripts/alpha.py": "A = 4\n"}, "second")
    _checked(repo)
    _git(other, "pull", "-q", str(repo), first)

    commands = _rebased(repo, other)

    assert _sized(commands) == ["scripts/alpha.py"]
    assert _named(commands, "no_comments.py")


@pytest.mark.feature("landing-checks-what-dev-moved")
def test_a_landing_check_without_a_green_head_grades_comments_and_leaves_the_fetch_to_the_landing(
    green: tuple[Path, Path],
) -> None:
    repo, other = green
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "mine")
    fetched = _git(repo, "rev-parse", "origin/dev")
    _commit(other, {"scripts/beta.py": "B = 3\n"}, "theirs")
    _git(other, "push", "-q", "origin", "HEAD:dev")
    runner = _Runner()

    assert ci_prepush.run(repo, ci_prepush.BASE, runner, landing=True) == 0

    commands = [command for command, _, _ in runner.calls]
    assert _sized(commands) == ["scripts/alpha.py"]
    assert _named(commands, "no_comments.py")
    assert _git(repo, "rev-parse", "origin/dev") == fetched
