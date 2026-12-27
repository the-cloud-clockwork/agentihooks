import json
import shutil
import subprocess
from pathlib import Path

import pytest

from hooks.lifecycle import landed
from hooks.lifecycle.lease import add_holder
from hooks.lifecycle.model import Holder
from hooks.lifecycle.run import sweep
from scripts import gc_cli

from .conftest import Repo, age, git, snap

URL = "https://github.com/acme/widgets.git"


@pytest.fixture
def hub(repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    git(repo.primary, "remote", "set-url", "origin", URL)
    git(repo.primary, "config", f"url.{repo.origin}.insteadOf", URL)
    pulls(tmp_path, monkeypatch, [])
    return repo


def pulls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, str]] | None) -> None:
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    answer = "exit 1" if rows is None else f"echo '{json.dumps(rows)}'"
    (folder / "gh").write_text(f"#!/usr/bin/env bash\n{answer}\n")
    (folder / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", str(folder), prepend=":")


def commit(tree: Path, name: str) -> None:
    (tree / name).write_text(f"{name}\n")
    git(tree, "add", name)
    git(tree, "commit", "-q", "-m", name)


def published(repo: Repo, name: str) -> Path:
    tree = repo.worktree(name)
    commit(tree, f"{name}.txt")
    git(tree, "push", "-q", "-u", "origin", name)
    return tree


def land(repo: Repo, tree: Path) -> None:
    """Land as swarm land does: dev moved, so the branch is rebased and dev gets other hashes than the published one."""
    commit(repo.primary, f"dev-before-{tree.name}")
    git(repo.primary, "push", "-q", "origin", "dev")
    git(tree, "fetch", "-q", "origin", "dev")
    git(tree, "rebase", "-q", "origin/dev")
    git(tree, "push", "-q", "origin", "HEAD:dev")
    git(repo.primary, "pull", "-q", "--ff-only", "origin", "dev")


def heads(repo: Repo) -> set[str]:
    return set(git(repo.origin, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").split())


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_whose_rebased_work_is_on_dev_goes_and_one_with_other_work_stays(hub: Repo) -> None:
    land(hub, published(hub, "done"))
    half = published(hub, "half")
    land(hub, half)
    commit(half, "later.txt")
    git(half, "push", "-q", "--force", "origin", "HEAD:half")
    published(hub, "open-work")
    said = landed.drop(hub.primary, ["done", "half", "open-work", "never-pushed"], act=True)
    assert said["done"] == landed.REMOVED
    assert said["half"] == said["open-work"] == "kept: it holds work that is not on dev"
    assert said["never-pushed"] == "not on GitHub"
    assert heads(hub) == {"dev", "half", "open-work"}


def indented(hub: Repo) -> str:
    """Publish a branch that differs from the work on dev in the indent of one line and return its name."""
    tree = hub.worktree("indented")
    (tree / "code.py").write_text("if a:\n    b()\n    c()\n")
    git(tree, "add", "code.py")
    git(tree, "commit", "-q", "-m", "inside")
    git(tree, "push", "-q", "-u", "origin", "indented")
    (hub.primary / "code.py").write_text("if a:\n    b()\nc()\n")
    git(hub.primary, "add", "code.py")
    git(hub.primary, "commit", "-q", "-m", "outside")
    git(hub.primary, "push", "-q", "origin", "dev")
    return tree.name


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_that_differs_from_dev_in_whitespace_alone_stays(hub: Repo) -> None:
    name = indented(hub)
    assert landed.drop(hub.primary, [name], act=True) == {name: "kept: it holds work that is not on dev"}
    assert name in heads(hub)


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_git_without_a_verbatim_patch_id_gives_the_same_judgement(hub: Repo, tmp_path: Path) -> None:
    land(hub, published(hub, "done"))
    published(hub, "open-work")
    name = indented(hub)
    real, older = shutil.which("git"), tmp_path / "bin" / "git"
    refusal = 'echo "usage: git patch-id [--stable | --unstable]" >&2; exit 129'
    older.write_text(
        f'#!/usr/bin/env bash\nfor word; do [[ "$word" != --verbatim ]] || {{ {refusal}; }}; done\nexec {real} "$@"\n'
    )
    older.chmod(0o755)
    said = landed.drop(hub.primary, ["done", "open-work", name], act=True)
    assert said["done"] == landed.REMOVED
    assert said["open-work"] == said[name] == "kept: it holds work that is not on dev"
    assert heads(hub) == {"dev", "open-work", name}


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_binary_file_is_compared_by_its_content(hub: Repo) -> None:
    for name in ("same", "other"):
        tree = hub.worktree(name)
        (tree / f"{name}.bin").write_bytes(b"\0branch")
        git(tree, "add", f"{name}.bin")
        git(tree, "commit", "-q", "-m", name)
        git(tree, "push", "-q", "-u", "origin", name)
        (hub.primary / f"{name}.bin").write_bytes(b"\0branch" if name == "same" else b"\0trunk!")
        git(hub.primary, "add", f"{name}.bin")
        git(hub.primary, "commit", "-q", "-m", f"{name} on dev")
    git(hub.primary, "push", "-q", "origin", "dev")
    said = landed.drop(hub.primary, ["same", "other"], act=True)
    assert said == {"same": landed.REMOVED, "other": "kept: it holds work that is not on dev"}
    assert heads(hub) == {"dev", "other"}


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_that_cannot_be_judged_stays_and_hides_no_removal(hub: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("first", "second"):
        land(hub, published(hub, name))
    broken, judged = git(hub.origin, "rev-parse", "second"), landed.judge

    def judge(primary: Path, dev: str, tip: str) -> str:
        if tip == broken:
            raise subprocess.TimeoutExpired("git log", 1)
        return judged(primary, dev, tip)

    monkeypatch.setattr(landed, "judge", judge)
    said = landed.drop(hub.primary, ["first", "second"], act=True)
    assert said["first"] == landed.REMOVED
    assert said["second"].startswith("kept: ")
    assert heads(hub) == {"dev", "second"}


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_worktree_whose_branch_cannot_be_read_holds_every_branch(hub: Repo) -> None:
    tree = hub.worktree("unread")
    Path(git(tree, "rev-parse", "--absolute-git-dir"), "HEAD").write_text("broken\n")
    with pytest.raises(landed.Unread):
        landed.unshared(hub.primary, ["done"])


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_with_a_merge_commit_stays(hub: Repo) -> None:
    tree = published(hub, "joined")
    commit(hub.primary, "side")
    git(hub.primary, "push", "-q", "origin", "dev")
    git(tree, "fetch", "-q", "origin", "dev")
    git(tree, "merge", "-q", "--no-edit", "origin/dev")
    git(tree, "push", "-q", "origin", "joined")
    git(hub.primary, "cherry-pick", "joined^1")
    git(hub.primary, "push", "-q", "origin", "dev")
    assert landed.drop(hub.primary, ["joined"], act=True) == {"joined": "kept: it holds a merge commit"}
    assert "joined" in heads(hub)


@pytest.mark.feature("landed-branch-leaves-github")
def test_the_head_and_the_base_of_an_open_pull_request_stay(
    hub: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("head", "base"):
        land(hub, published(hub, name))
    pulls(tmp_path, monkeypatch, [{"headRefName": "head", "baseRefName": "base"}])
    said = landed.drop(hub.primary, ["head", "base"], act=True)
    assert set(said.values()) == {"kept: an open pull request uses it"}
    assert {"head", "base"} <= heads(hub)


@pytest.mark.feature("landed-branch-leaves-github")
def test_every_branch_stays_when_github_names_no_open_pull_requests(
    hub: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    land(hub, published(hub, "done"))
    pulls(tmp_path, monkeypatch, None)
    assert landed.drop(hub.primary, ["done"], act=True)["done"].startswith("kept: ")
    assert "done" in heads(hub)


@pytest.mark.parametrize(
    "name", ["dev", "main", "master", "v1", "trunk", "diffcheck/lab-plant-x", "gh-readonly-queue/dev/pr-1"]
)
@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_no_agent_landed_stays_though_dev_holds_its_head(hub: Repo, name: str) -> None:
    if name != "dev":
        git(hub.primary, "push", "-q", "origin", f"dev:refs/heads/{name}")
    git(hub.origin, "symbolic-ref", "HEAD", "refs/heads/trunk" if name == "trunk" else "refs/heads/dev")
    assert landed.drop(hub.primary, [name], act=True) == {name: "kept: protected"}
    assert name in heads(hub)


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_branch_that_moved_after_the_judgement_stays(hub: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = published(hub, "moving")
    land(hub, tree)
    judged = landed.judge

    def moved(primary: Path, dev: str, tip: str) -> str:
        said = judged(primary, dev, tip)
        commit(tree, "new-work.txt")
        git(tree, "push", "-q", "--force", "origin", "HEAD:moving")
        return said

    monkeypatch.setattr(landed, "judge", moved)
    assert landed.drop(hub.primary, ["moving"], act=True)["moving"].startswith("kept: ")
    assert git(hub.origin, "rev-parse", "moving") == git(tree, "rev-parse", "HEAD")


@pytest.mark.feature("landed-branch-leaves-github")
def test_the_sweep_removes_the_published_branch_of_an_ended_owner_only(hub: Repo, tmp_path: Path) -> None:
    ended, parked, shared = (published(hub, name) for name in ("ended", "parked", "shared"))
    land(hub, ended)
    land(hub, shared)
    follower = hub.worktree("follower")
    git(follower, "branch", "-q", "--set-upstream-to", "origin/shared")
    for tree in (ended, parked, shared):
        add_holder(tree, "worktree", Holder("sess-gone", 4242, 77, "boot-1"), 0.0)
        age(tree, 60)
    view = snap(uptime=10_000)
    report = sweep([hub.root()], view, tmp_path / "state", act=True, fresh=lambda: view)
    said = {Path(item["path"]).name: item["outcome"] for item in report["findings"]}
    assert said["ended"] == f"removed; ended: {landed.REMOVED}"
    assert said["parked"] == said["shared"] == "removed"
    assert heads(hub) == {"dev", "parked", "shared"}


@pytest.mark.feature("landed-branch-leaves-github")
def test_the_command_reports_and_removes_only_with_enforce(hub: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    land(hub, published(hub, "done"))
    ask = ["gc", "--landed", str(hub.primary), "--branch", "done"]
    assert gc_cli.main(ask) == 0
    assert capsys.readouterr().out == f"done: {landed.LANDED}\n"
    assert "done" in heads(hub)
    assert gc_cli.main([*ask, "--enforce"]) == 0
    assert capsys.readouterr().out == f"done: {landed.REMOVED}\n"
    assert "done" not in heads(hub)


@pytest.mark.feature("landed-branch-leaves-github")
def test_a_repository_outside_github_is_left_alone(repo: Repo) -> None:
    land(repo, published(repo, "done"))
    assert landed.drop(repo.primary, ["done"], act=True) == {"done": "kept: origin is not on GitHub"}
    assert subprocess.run(["git", "-C", str(repo.origin), "rev-parse", "-q", "--verify", "done"]).returncode == 0


@pytest.mark.feature("landed-branch-leaves-github")
def test_the_registered_check_fails_on_a_judgement_that_never_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import landed_branch_leaves
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["landed-branch-leaves-github"] is landed_branch_leaves.leaves
    assert landed_branch_leaves.leaves()
    for answer in (landed.LANDED, "kept: it holds work that is not on dev"):
        monkeypatch.setattr(landed, "judge", lambda *_, said=answer: said)
        assert not landed_branch_leaves.leaves()
