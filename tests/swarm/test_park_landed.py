import json
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from scripts.swarm import stack
from tests.swarm.test_cli import env
from tests.swarm.test_stack import AGENT, DEPENDENCY_PR, Parked, _dev_answers, _state, park, parked

_fixture = env, parked


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def landed_tree(parked: Parked, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    repo, origin = tmp_path / "repo", tmp_path / "origin.git"
    root = tmp_path / "worktrees"
    top = root / "repo" / "engineer-a1b2c3-0001"
    git(tmp_path, "init", "--bare", str(origin))
    git(tmp_path, "init", "-b", "dev", str(repo))
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "core.hooksPath", "/dev/null")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "commit", "--allow-empty", "-m", "Initial")
    git(repo, "push", "-u", "origin", "dev")
    git(repo, "worktree", "add", "-b", "eng-t1", str(top))
    (top / "task.txt").write_text("task work\n")
    git(top, "add", "task.txt")
    git(top, "commit", "-m", "Task work")
    git(top, "push", "-u", "origin", "eng-t1")
    previous = git(top, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", "Concurrent dev work")
    git(repo, "push", "origin", "dev")
    git(top, "rebase", "origin/dev")
    assert git(top, "rev-parse", "HEAD") != previous
    git(top, "push", "origin", "HEAD:dev")
    monkeypatch.chdir(top)
    original = parked[3]

    def shell(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
        if argv == ["bash", str(stack.WT_SCRIPT), "root"]:
            return subprocess.CompletedProcess(argv, 0, stdout=str(root) + "\n", stderr="")
        return original(argv)

    monkeypatch.setattr(stack, "shell", shell)
    parked[1].rows["a"].update(branch="", kind="ops")
    return repo, top, previous


def assert_parked(parked: Parked, capsys: pytest.CaptureFixture[str], removed: str) -> None:
    assert park(parked[4]) == 0
    assert json.loads(capsys.readouterr().out)["worktree_removed"] == removed
    assert parked[1].rows["t1"]["parked_on"] == ["a"]
    assert parked[0].handoff("sw", "t1") == parked[4].read_text()
    assert [agent.state for agent in parked[0].agents("sw") if agent.name == AGENT] == ["finished"]


def assert_refused(parked: Parked, capsys: pytest.CaptureFixture[str], message: str) -> None:
    assert park(parked[4]) == 1
    assert message in capsys.readouterr().err
    assert "parked_on" not in parked[1].rows["t1"]
    assert not parked[0].handoff("sw", "t1")
    assert [agent.state for agent in parked[0].agents("sw") if agent.name == AGENT] == ["working"]


@pytest.mark.feature("swarm-park-after-landing")
def test_park_accepts_a_rebased_head_on_dev_with_an_old_remote_branch(
    parked: Parked, landed_tree: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    _, top, previous = landed_tree
    assert git(top, "ls-remote", "--heads", "origin", "eng-t1").split()[0] == previous
    assert_parked(parked, capsys, str(top))


@pytest.mark.feature("swarm-park-after-landing")
def test_the_shared_push_check_accepts_dev_when_the_old_remote_branch_differs(
    landed_tree: tuple[Path, Path, str],
) -> None:
    assert stack.pushed(landed_tree[1], "eng-t1") is False


@pytest.mark.feature("swarm-park-after-landing")
def test_park_still_refuses_a_commit_neither_the_branch_nor_dev_contains(
    parked: Parked, landed_tree: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    top = landed_tree[1]
    git(top, "commit", "--allow-empty", "-m", "Unpublished task work")
    with pytest.raises(stack.Unpushed, match="holds commits origin lacks"):
        stack.pushed(top, "eng-t1")
    assert_refused(parked, capsys, "the worktree holds commits origin lacks")


@pytest.mark.feature("swarm-park-after-landing")
def test_park_still_refuses_dirty_work_after_the_head_landed(
    parked: Parked, landed_tree: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    (landed_tree[1] / "task.txt").write_text("unfinished work\n")
    assert_refused(parked, capsys, "the worktree holds uncommitted changes")


@pytest.mark.feature("swarm-park-after-landing")
def test_park_still_refuses_without_an_open_dependency_after_landing(
    parked: Parked, landed_tree: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str]
) -> None:
    parked[1].rows["a"]["state"] = "done"
    assert_refused(parked, capsys, "the task has no open dependency")


@pytest.mark.parametrize("branch", ["eng-t1", ""])
@pytest.mark.feature("swarm-park-after-landing")
def test_park_accepts_a_recorded_dev_landing_after_the_worktree_and_branch_are_removed(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    branch: str,
) -> None:
    repo, top, _ = landed_tree
    head = git(top, "rev-parse", "HEAD")
    parked[1].rows["t1"].update(branch=branch, pr_url=f"https://github.com/o/r/commit/{head}")
    monkeypatch.chdir(repo)
    git(repo, "worktree", "remove", str(top))
    git(repo, "push", "origin", "--delete", "eng-t1")
    _dev_answers(monkeypatch, "ahead")
    assert_parked(parked, capsys, "")


@pytest.mark.feature("swarm-park-after-landing")
def test_a_recorded_landing_never_excuses_a_task_worktree_with_unfinished_work_elsewhere(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, top, _ = landed_tree
    head = git(top, "rev-parse", "HEAD")
    parked[1].rows["t1"]["pr_url"] = f"https://github.com/o/r/commit/{head}"
    (top / "task.txt").write_text("unfinished work\n")
    monkeypatch.chdir(repo)
    _dev_answers(monkeypatch, "ahead")
    assert park(parked[4]) == 1
    capsys.readouterr()
    assert "parked_on" not in parked[1].rows["t1"]
    assert not parked[0].handoff("sw", "t1")
    assert top.is_dir()


@pytest.mark.parametrize("status", ["behind", ""])
@pytest.mark.feature("swarm-park-after-landing")
def test_a_missing_worktree_requires_a_verified_landing_on_dev(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
) -> None:
    repo, top, _ = landed_tree
    head = git(top, "rev-parse", "HEAD")
    parked[1].rows["t1"]["pr_url"] = f"https://github.com/o/r/commit/{head}"
    monkeypatch.chdir(repo)
    git(repo, "worktree", "remove", str(top))
    _dev_answers(monkeypatch, status)
    assert park(parked[4]) == 1
    capsys.readouterr()
    assert "parked_on" not in parked[1].rows["t1"]
    assert not parked[0].handoff("sw", "t1")


@pytest.mark.parametrize("from_primary", [False, True])
@pytest.mark.parametrize("unfinished", ["dirty", "commit"])
@pytest.mark.feature("swarm-park-after-landing")
def test_a_detached_task_worktree_never_counts_as_absent(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    from_primary: bool,
    unfinished: str,
) -> None:
    repo, top, _ = landed_tree
    head = git(top, "rev-parse", "HEAD")
    parked[1].rows["t1"]["pr_url"] = f"https://github.com/o/r/commit/{head}"
    git(top, "switch", "--detach")
    if unfinished == "dirty":
        (top / "task.txt").write_text("unfinished work\n")
    else:
        git(top, "commit", "--allow-empty", "-m", "Unpublished detached work")
    if from_primary:
        monkeypatch.chdir(repo)
    _dev_answers(monkeypatch, "ahead")
    assert park(parked[4]) == 1
    capsys.readouterr()
    assert "parked_on" not in parked[1].rows["t1"]
    assert not parked[0].handoff("sw", "t1")
    assert top.is_dir()


OWN = "engineer-a1b2c3-0001"


def swarm_repo(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REPO", str(repo))


def clean_up(
    landed_tree: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch, message: str = "fix: the parser; task t1"
) -> tuple[Path, str]:
    repo, top, _ = landed_tree
    git(top, "commit", "--allow-empty", "-m", message)
    landed = git(top, "rev-parse", "HEAD")
    git(top, "commit", "--allow-empty", "-m", "fix: the work of task t10, refs #70")
    git(top, "push", "origin", "HEAD:dev")
    monkeypatch.chdir(repo)
    git(repo, "worktree", "remove", str(top))
    git(repo, "push", "origin", "--delete", "eng-t1")
    (repo / "others.txt").write_text("an untracked file of somebody else\n")
    swarm_repo(monkeypatch, repo)
    return repo, landed


def stand_outside_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)


@pytest.fixture(params=["checkout", "outside"])
def stand(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], None]:
    return partial(stand_outside_git, monkeypatch, tmp_path) if request.param == "outside" else lambda: None


@pytest.mark.parametrize(
    "landing", [("eng-t1", "fix: the parser; task t1"), ("", "fix: the parser, closes #7")], ids=["task", "issue"]
)
@pytest.mark.feature("swarm-park-after-landing")
def test_park_finds_the_landing_dev_names_once_the_worktree_is_gone(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stand: Callable[[], None],
    landing: tuple[str, str],
) -> None:
    branch, message = landing
    repo, landed = clean_up(landed_tree, monkeypatch, message)
    monkeypatch.setattr(stack, "origin_key", lambda root: "github.com/o/r")
    parked[1].rows["t1"]["branch"] = branch
    stand()
    assert_parked(parked, capsys, "")
    row = parked[1].rows["t1"]
    assert (row["stacked_base"], row["branch"]) == (landed, branch or OWN)
    note = "Landed on dev and parked until Build the parser is done. The next engineer finishes it from dev."
    assert parked[1].comments[-1] == ("sw", "t1", note, AGENT)
    body = f"body=Landed on dev as `{landed}` and parked until a is done. The next engineer finishes it from dev."
    assert parked[3].comments()[-1][-1] == body
    assert (repo / "others.txt").is_file()


@pytest.mark.feature("swarm-park-after-landing")
def test_park_takes_the_recorded_landing_from_a_folder_outside_git(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, landed = clean_up(landed_tree, monkeypatch, "fix: the parser")
    parked[1].rows["t1"]["pr_url"] = f"https://github.com/o/r/commit/{landed}"
    _dev_answers(monkeypatch, "ahead")
    stand_outside_git(monkeypatch, tmp_path)
    assert_parked(parked, capsys, "")
    assert parked[1].rows["t1"]["stacked_base"] == landed


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.feature("swarm-park-after-landing")
def test_park_takes_the_commit_dev_names_for_a_merged_pull_request(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: bool,
) -> None:
    repo, landed = clean_up(landed_tree, monkeypatch, "fix: the parser; task t1" if named else "fix: the parser")
    parked[1].rows["t1"]["pr_url"] = DEPENDENCY_PR
    monkeypatch.setattr(stack, "change", lambda url, refused: _state(merged=True))
    assert_parked(parked, capsys, "")
    assert parked[1].rows["t1"]["stacked_base"] == (landed if named else git(repo, "rev-parse", "origin/dev"))


@pytest.mark.feature("swarm-park-after-landing")
def test_park_refuses_a_missing_worktree_when_dev_names_no_landing(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_up(landed_tree, monkeypatch, "fix: the parser")
    assert_refused(parked, capsys, "dev holds no commit that names the task or its issue")


@pytest.mark.parametrize("branch", ["eng-t1", OWN, f"{OWN}-2"])
@pytest.mark.feature("swarm-park-after-landing")
def test_park_refuses_a_left_task_branch_with_commits_origin_lacks(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    branch: str,
) -> None:
    repo, landed = clean_up(landed_tree, monkeypatch)
    unpublished = git(repo, "commit-tree", f"{landed}^{{tree}}", "-p", landed, "-m", "Unpublished task work")
    git(repo, "update-ref", f"refs/heads/{branch}", unpublished)
    assert_refused(parked, capsys, f"branch {branch} holds commits origin lacks")


@pytest.mark.feature("swarm-park-after-landing")
def test_park_refuses_unfinished_work_in_a_worktree_of_another_name(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _ = clean_up(landed_tree, monkeypatch)
    other = landed_tree[1].with_name("other")
    git(repo, "worktree", "add", "-b", "other", str(other), "origin/dev")
    (other / "task.txt").write_text("unfinished work\n")
    monkeypatch.chdir(other)
    assert_refused(parked, capsys, "the worktree holds uncommitted changes")


@pytest.mark.feature("swarm-park-after-landing")
def test_park_names_the_task_worktree_that_is_still_there(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stand: Callable[[], None],
) -> None:
    repo, top, _ = landed_tree
    git(top, "commit", "--allow-empty", "-m", "fix: the parser; task t1")
    git(top, "push", "origin", "HEAD:dev")
    (top / "task.txt").write_text("unfinished work\n")
    monkeypatch.chdir(repo)
    swarm_repo(monkeypatch, repo)
    stand()
    assert_refused(parked, capsys, f"the task worktree {top} is still there; run park from inside it")


@pytest.mark.feature("swarm-park-after-landing")
def test_park_still_asks_for_an_open_dependency_once_the_worktree_is_gone(
    parked: Parked,
    landed_tree: tuple[Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clean_up(landed_tree, monkeypatch)
    parked[1].rows["a"]["state"] = "done"
    assert_refused(parked, capsys, "the task has no open dependency")
