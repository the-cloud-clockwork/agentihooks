"""A worker whose node mirror does not hold a fresh head yet waits for the mirror's next refresh, outside its tree lock,
and cuts the tree again; a head the mirror still refuses ends the unit as unserved."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scripts.ci_lab import executors, metrics, node_refresh, worktrees

pytestmark = pytest.mark.unit


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@dataclass
class Node:
    """A repository, the node mirror that holds what its last refresh brought, and the refreshes a worker waited for."""

    origin: Path
    mirror: Path
    store: Path
    trees: Path
    waited: list[Path] = field(default_factory=list[Path])

    def refresh(self) -> None:
        git(self.mirror, "fetch", "-q", "--prune", str(self.origin), "+refs/heads/*:refs/heads/*")

    def pod(self, refreshed: Callable[[Path], bool] | None) -> executors.Trees:
        mirror = worktrees.Mirror(node=self.mirror, store=self.store, remote=str(self.mirror))
        return executors.Trees(worktrees.Worktrees(mirror, self.trees, 4), refreshed=refreshed)

    def arrives_after(self, refreshes: int) -> Callable[[Path], bool]:
        def refreshed(node: Path) -> bool:
            self.waited.append(node)
            if len(self.waited) == refreshes:
                self.refresh()
            return True

        return refreshed

    def stale(self, node: Path) -> bool:
        self.waited.append(node)
        return False


@pytest.fixture
def node(tmp_path: Path) -> Node:
    origin, mirror = tmp_path / "origin", tmp_path / "node"
    git(tmp_path, "init", "-q", "-b", "main", str(origin))
    commit(origin, "base")
    git(tmp_path, "init", "-q", "--bare", str(mirror))
    found = Node(origin, mirror, tmp_path / "store", tmp_path / "trees")
    found.refresh()
    return found


@pytest.mark.parametrize("refreshes", [1, 2])
@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_head_the_node_mirror_gets_with_a_later_refresh_is_cut_once_it_arrived(node: Node, refreshes: int) -> None:
    head = commit(node.origin, "fresh")
    with node.pod(node.arrives_after(refreshes)).shared(head) as ((tree,), (fetched,)):
        assert (tree / "fresh").read_text() == "fresh"
    assert fetched
    assert node.waited == [node.mirror] * refreshes


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_head_the_mirror_still_refuses_after_two_refreshes_is_unserved(node: Node) -> None:
    head = commit(node.origin, "fresh")
    with pytest.raises(worktrees.Unserved), node.pod(node.arrives_after(3)).shared(head):
        raise AssertionError("no tree of a head the mirror never got")
    assert node.waited == [node.mirror] * 2


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_mirror_that_was_not_refreshed_within_the_wait_ends_the_unit_unserved(node: Node) -> None:
    head = commit(node.origin, "fresh")
    with pytest.raises(worktrees.Unserved), node.pod(node.stale).shared(head):
        raise AssertionError("no tree of a head the mirror never got")
    assert node.waited == [node.mirror]


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_trees_with_no_refresh_to_wait_for_refuse_a_head_at_the_first_fetch(node: Node) -> None:
    head = commit(node.origin, "fresh")
    with pytest.raises(worktrees.Unserved), node.pod(None).shared(head):
        raise AssertionError("no tree of a head the mirror never got")


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_the_wait_for_a_refresh_holds_no_tree_lock(node: Node) -> None:
    head = commit(node.origin, "fresh")
    held: list[bool] = []
    arrives = node.arrives_after(1)

    def refreshed(mirror: Path) -> bool:
        held.append(pod.lock.locked())
        return arrives(mirror)

    pod = node.pod(refreshed)
    with pod.shared(head):
        assert held == [False]


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_private_tree_and_a_base_of_a_fresh_head_wait_for_the_refresh_too(node: Node) -> None:
    head = commit(node.origin, "fresh")
    pod = node.pod(node.arrives_after(1))
    with pod.owned(head, head) as (tree, fetched):
        assert (tree / "fresh").read_text() == "fresh"
        assert fetched
    later = commit(node.origin, "later")
    pod = node.pod(node.arrives_after(2))
    assert pod.hold(later) is True
    assert git(node.store, "cat-file", "-t", later) == "commit"
    assert len(node.waited) == 2


def _stamped(tmp_path: Path, text: str | None) -> Path:
    mirror = tmp_path / "node"
    mirror.mkdir()
    if text is not None:
        (mirror / metrics.FETCHED_AT).write_text(text)
    return mirror


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_refresh_is_seen_when_the_stamp_of_the_node_cache_moves(tmp_path: Path) -> None:
    mirror = _stamped(tmp_path, "100\n")
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 3:
            (mirror / metrics.FETCHED_AT).write_text("162\n")

    assert node_refresh.refreshed(mirror, 150.0, sleep, lambda: sum(slept)) is True
    assert slept == [node_refresh.POLL_S] * 3


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_stamp_that_does_not_move_is_no_refresh_once_the_wait_is_over(tmp_path: Path) -> None:
    mirror = _stamped(tmp_path, "100\n")
    slept: list[float] = []
    assert node_refresh.refreshed(mirror, 3 * node_refresh.POLL_S, slept.append, lambda: sum(slept)) is False
    assert slept == [node_refresh.POLL_S] * 3


@pytest.mark.feature("lab-fresh-head-waits-for-mirror")
def test_a_mirror_no_node_cache_stamps_is_not_waited_for(tmp_path: Path) -> None:
    slept: list[float] = []
    assert node_refresh.refreshed(_stamped(tmp_path, None), 150.0, slept.append, lambda: sum(slept)) is False
    assert slept == []
