import subprocess
from pathlib import Path

import pytest

from scripts import ci_graded_base

QUEUE = "github-merge-queue[bot]"


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _commit(root: Path, name: str, message: str = "") -> str:
    (root / name).write_text(name)
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", message or name)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "test")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _outputs(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


@pytest.mark.feature("ci-direct-dev-push-fully-graded")
@pytest.mark.parametrize(
    ("actor", "starts_at_graded", "graded_start"),
    [(QUEUE, True, "true"), (QUEUE, False, "false"), ("nestorcolt", True, "false"), ("nestorcolt", False, "false")],
)
def test_a_dev_push_grades_from_the_promoted_revision_and_only_a_queue_push_starting_there_skips(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actor: str, starts_at_graded: bool, graded_start: str
) -> None:
    graded = _commit(repo, "graded.py")
    ungraded = _commit(repo, "red.py")
    _git(repo, "checkout", "-q", "-b", "main")
    _commit(repo, "snapshot.py", f"Promote green dev to main\n\nGraded dev revision: {graded}\n")
    _git(repo, "checkout", "-q", "dev")
    _commit(repo, "pushed.py")
    output = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    before = graded if starts_at_graded else ungraded
    assert ci_graded_base.main(["--promoted", "main", "--before", before, "--actor", actor]) == 0
    assert _outputs(output) == {"base": graded, "graded_start": graded_start}


@pytest.mark.feature("ci-direct-dev-push-fully-graded")
@pytest.mark.parametrize("trailer", ["", "Graded dev revision: " + "f" * 40])
def test_a_promotion_naming_no_graded_revision_in_the_history_fails_closed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trailer: str
) -> None:
    _commit(repo, "dev.py")
    _git(repo, "checkout", "-q", "-b", "main")
    _commit(repo, "snapshot.py", f"Promote\n\n{trailer}\n")
    _git(repo, "checkout", "-q", "dev")
    output = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert ci_graded_base.main(["--promoted", "main", "--before", "0" * 40, "--actor", QUEUE]) == 1
    assert not output.exists()
