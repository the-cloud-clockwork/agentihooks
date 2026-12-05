import subprocess
from pathlib import Path

import pytest

from scripts.ci_changelog_fragments import grade, main

pytestmark = pytest.mark.unit

REFUSED = "a pull request from the branch carrier adds its fragment as changelog.d/carrier.md"
UNHEADED = "its first line is no section heading, so the release notes file its entries under Changed"
STACKED = ["changelog.d/carrier.md", "changelog.d/dependency.md"]


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.STDOUT).strip()


def _fragment(root: Path, name: str, text: str = "") -> None:
    (root / "changelog.d").mkdir(exist_ok=True)
    (root / "changelog.d" / f"{name}.md").write_text(text or f"### Fixed\n\n- {name}.\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", name)


def _repository(tmp_path: Path) -> Path:
    root = tmp_path / "repository"
    _git(tmp_path, "init", "-q", "-b", "dev", str(root))
    _git(root, "config", "user.name", "test")
    _git(root, "config", "user.email", "test@example.test")
    _fragment(root, "README", "# Changelog fragments\n")
    return root


def _branch(root: Path, name: str, start: str = "dev") -> None:
    _git(root, "checkout", "-qb", name, start)


def _publish(root: Path, *branches: str) -> None:
    for branch in branches:
        _git(root, "update-ref", f"refs/remotes/origin/{branch}", branch)


def _select(tmp_path: Path, root: Path, branch: str) -> tuple[Path, Path]:
    _git(root, "checkout", "-q", "--detach", "dev")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", branch)
    base, head = tmp_path / "base", tmp_path / "head"
    _git(root, "worktree", "add", "--detach", str(base), "dev")
    _git(root, "worktree", "add", "--detach", str(head), "HEAD")
    return base, head


def _dependency(root: Path) -> None:
    _branch(root, "dependency")
    _fragment(root, "dependency")


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_carrier_that_merged_its_dependency_passes_with_the_dependency_fragment_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repository(tmp_path)
    _dependency(root)
    _branch(root, "carrier")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", "dependency")
    _fragment(root, "carrier")
    _publish(root, "dev", "dependency", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (STACKED, [])
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert main(["--base", str(base), "--head", str(head), "--branch", "carrier"]) == 0
    assert capsys.readouterr().out == "Changelog fragments: 2 added, 0 problems\n"


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_carrier_cut_from_its_dependency_passes_with_the_dependency_fragment_unchanged(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _dependency(root)
    _branch(root, "carrier", "dependency")
    _fragment(root, "carrier")
    _publish(root, "dev", "dependency", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (STACKED, [])


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_inherited_dependency_fragment_without_a_section_heading_is_refused(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _branch(root, "dependency")
    _fragment(root, "dependency", "- Unheaded entry.\n")
    _branch(root, "carrier", "dependency")
    _fragment(root, "carrier")
    _publish(root, "dev", "dependency", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (STACKED, [f"changelog.d/dependency.md: {UNHEADED}"])


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_carrier_that_edits_its_dependency_fragment_is_refused(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _dependency(root)
    _branch(root, "carrier")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", "dependency")
    _fragment(root, "dependency", "### Fixed\n\n- Edited on the carrier.\n")
    _fragment(root, "carrier")
    _publish(root, "dev", "dependency", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (
        ["changelog.d/carrier.md", "changelog.d/dependency.md"],
        [f"changelog.d/dependency.md: {REFUSED}"],
    )


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_plain_branch_off_dev_passes_with_its_own_fragment(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _branch(root, "carrier")
    _fragment(root, "carrier")
    _publish(root, "dev", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (["changelog.d/carrier.md"], [])


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_fragment_copied_from_a_branch_the_head_never_merged_is_refused(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _branch(root, "other")
    _fragment(root, "other")
    _branch(root, "carrier")
    (root / "changelog.d" / "other.md").write_text("### Fixed\n\n- other.\n")
    _fragment(root, "carrier")
    _publish(root, "dev", "other", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert subprocess.run(["git", "merge-base", "--is-ancestor", "other", "HEAD"], cwd=root).returncode == 1
    assert grade(base, head, "carrier", True) == (
        ["changelog.d/carrier.md", "changelog.d/other.md"],
        [f"changelog.d/other.md: {REFUSED}"],
    )


@pytest.mark.feature("changelog-fragment-inherited-from-unmerged-dependency")
def test_mirror_and_plant_refs_of_the_branch_never_vouch_for_its_misnamed_fragment(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _branch(root, "carrier")
    _fragment(root, "task")
    _git(root, "update-ref", "refs/remotes/origin/diffcheck/carrier-red", "carrier")
    _fragment(root, "carrier")
    _publish(root, "dev", "carrier")
    _git(root, "update-ref", "refs/remotes/origin/pr-1", "carrier")
    base, head = _select(tmp_path, root, "carrier")
    assert grade(base, head, "carrier", True) == (
        ["changelog.d/carrier.md", "changelog.d/task.md"],
        [f"changelog.d/task.md: {REFUSED}"],
    )
