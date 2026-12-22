"""A push to dev waits for a full Tests run that graded the same change."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import prepush_guard, push_grade
from hooks.hook_manager import BlockAction
from scripts import ci_prepush

pytestmark = pytest.mark.usefixtures("outside_a_guarded_repository")

WORKFLOW = "on:\n  workflow_dispatch:\n    inputs:\n      gate_plant:\njobs:\n  coverage-ratchet:\n    x: 1\n  type-gate-tree:\n    x: 1\n"
GREEN = {"coverage-ratchet": "success", "type-gate-tree (3.12)": "success", "lint": "failure"}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(root: Path, name: str, text: str, message: str = "change") -> str:
    (root / name).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".github" / "workflows").mkdir(parents=True)
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / ".github" / "workflows" / "test.yml").write_text(WORKFLOW)
    _commit(root, "a.txt", "one\n")
    _git(root, "remote", "add", "origin", str(tmp_path / "nowhere"))
    _git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(root, "checkout", "-q", "-b", "work")
    return root


class Hub:
    """GitHub's answers: dispatched runs, dev push runs and the jobs of each run."""

    def __init__(self) -> None:
        self.dispatched: list[dict[str, Any]] = []
        self.pushed: list[dict[str, Any]] = []
        self.jobs: dict[int, dict[str, str]] = {}

    def grade(self, run: int, commit: str, jobs: dict[str, str]) -> None:
        self.dispatched.append({"databaseId": run, "headSha": commit, "status": "in_progress", "conclusion": ""})
        self.jobs[run] = jobs

    def dev(self, run: int, conclusion: str) -> None:
        self.pushed.append({"databaseId": run, "headSha": "", "status": "completed", "conclusion": conclusion})

    def __call__(self, root: Path, *args: str) -> Any:
        if args[0] == "view":
            jobs = self.jobs[int(args[1])]
            return {"jobs": [{"name": name, "status": "queued", "conclusion": state} for name, state in jobs.items()]}
        return self.pushed if "push" in args else self.dispatched


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    answers = Hub()
    monkeypatch.setattr(push_grade, "_gh", answers)
    return answers


def _refused(root: Path) -> str:
    return push_grade.refusal(root, "origin", "HEAD") or ""


@pytest.mark.feature("dev-push-needs-full-tests-grade")
def test_a_change_no_full_run_graded_is_refused_and_names_the_way(repo: Path, hub: Hub) -> None:
    hub.grade(6, _git(repo, "rev-parse", "HEAD"), GREEN)
    hub.grade(7, "f" * 40, GREEN)
    _commit(repo, "b.txt", "new\n")
    text = _refused(repo)
    assert "no full Tests run on this change was found" in text
    assert "gh workflow run test.yml --ref <branch> -f gate_plant=true -f base=origin/dev" in text


def test_a_graded_head_goes_whatever_its_other_jobs_say(repo: Path, hub: Hub) -> None:
    head = _commit(repo, "b.txt", "new\n")
    hub.grade(8, head, {**GREEN, "coverage-ratchet": "failure"})
    hub.grade(7, head, GREEN)
    assert _refused(repo) == ""


@pytest.mark.parametrize(
    ("jobs", "words"),
    [
        (
            {**GREEN, "coverage-ratchet": "skipped"},
            "run 7 reads coverage-ratchet skipped, type-gate-tree (3.12) success",
        ),
        ({"coverage-ratchet": ""}, "run 7 reads coverage-ratchet queued, type-gate-tree (3.12) missing"),
    ],
)
def test_a_red_or_unfinished_grade_is_refused_by_name(repo: Path, hub: Hub, jobs: dict[str, str], words: str) -> None:
    hub.grade(7, _commit(repo, "b.txt", "new\n"), jobs)
    assert words in _refused(repo)


@pytest.mark.feature("dev-push-needs-full-tests-grade")
@pytest.mark.parametrize(("touched", "goes"), [("c.txt", True), ("a.txt", False)])
def test_a_clean_rebase_keeps_the_grade_unless_dev_changed_a_file_of_the_change(
    repo: Path, hub: Hub, touched: str, goes: bool
) -> None:
    (repo / "a.txt").write_text("".join(f"{line}\n" for line in range(40)))
    _commit(repo, "a.txt", (repo / "a.txt").read_text())
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    lines = (repo / "a.txt").read_text()
    graded = _commit(repo, "a.txt", lines.replace("39\n", "last\n"))
    hub.grade(7, graded, GREEN)
    _git(repo, "checkout", "-q", "--detach", "origin/dev")
    _commit(repo, touched, lines.replace("0\n", "first\n", 1) if touched == "a.txt" else "other\n")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _git(repo, "cherry-pick", graded)
    assert (_refused(repo) == "") is goes


@pytest.mark.feature("dev-push-needs-full-tests-grade")
@pytest.mark.parametrize(
    ("runs", "goes"),
    [
        ([(9, "cancelled"), (5, "failure"), (4, "success")], True),
        ([(9, "success"), (5, "failure")], False),
        ([(9, "failure"), (4, "success"), (5, "failure")], False),
        ([], False),
    ],
)
def test_a_repair_names_a_dev_run_that_failed_since_dev_was_green(
    repo: Path, hub: Hub, runs: list[tuple[int, str]], goes: bool
) -> None:
    for run, conclusion in runs:
        hub.dev(run, conclusion)
    _commit(repo, "b.txt", "new\n", "Fix the row\n\nRepairs dev run 5")
    assert (_refused(repo) == "") is goes


def test_an_ungraded_repository_an_empty_push_and_the_switch_need_no_grade(
    repo: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _refused(repo) == ""
    _commit(repo, "b.txt", "new\n")
    assert _refused(repo) != ""
    monkeypatch.setenv(push_grade.SWITCH, "off")
    monkeypatch.setattr(push_grade, "refusal", None)
    assert push_grade.held(repo, "origin", "HEAD") is None
    monkeypatch.undo()
    (repo / ".github" / "workflows" / "test.yml").unlink()
    assert _refused(repo) == ""


@pytest.mark.parametrize(
    ("command", "blocked"),
    [
        ("git push origin HEAD:dev", True),
        ("git push origin work:refs/heads/dev", True),
        ("git push origin dev", False),
        ("git push -u origin work", False),
        ("git push origin HEAD:other", False),
    ],
)
def test_enforce_stops_only_a_push_of_a_change_to_dev(
    repo: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch, command: str, blocked: bool
) -> None:
    monkeypatch.setenv(push_grade.SWITCH, "enforce")
    head = _commit(repo, "b.txt", "new\n")
    ci_prepush.stamp_path(repo).write_text(head + "\n")
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}
    if not blocked:
        prepush_guard.check_prepush(payload)
        return
    with pytest.raises(BlockAction, match="has no green full Tests run"):
        prepush_guard.check_prepush(payload)


@pytest.mark.feature("dev-push-needs-full-tests-grade")
def test_by_default_the_push_goes_and_the_log_names_the_one_it_would_have_stopped(
    repo: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[tuple[str, dict[str, str]]] = []

    def note(message: str, entry: dict[str, str]) -> None:
        written.append((message, entry))

    monkeypatch.delenv(push_grade.SWITCH, raising=False)
    monkeypatch.setattr(push_grade, "log", note)
    head = _commit(repo, "b.txt", "new\n", "Add b")
    ci_prepush.stamp_path(repo).write_text(head + "\n")
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:dev"}, "cwd": str(repo)}
    prepush_guard.check_prepush(payload)
    [(message, entry)] = written
    assert message == "push_grade log only: this push would have been stopped"
    assert (entry["head"], entry["subject"], entry["to"]) == (head, "Add b", "origin/dev")
    assert "no full Tests run on this change was found" in entry["reason"]
    hub.grade(7, head, GREEN)
    prepush_guard.check_prepush(payload)
    assert len(written) == 1


def test_github_is_asked_through_gh_in_the_repository(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[list[str], Path]] = []

    def answer(command: list[str], root: Path, given: str | None = None) -> str:
        asked.append((command, root))
        return "[]"

    monkeypatch.setattr(push_grade, "_run", answer)
    assert push_grade._runs(repo, "push", "--branch", "dev") == []  # pyright: ignore[reportPrivateUsage]
    assert asked == [
        (
            "gh run list --workflow test.yml --event push --limit 40 --json databaseId,headSha,status,conclusion "
            "--branch dev".split(),
            repo,
        )
    ]
