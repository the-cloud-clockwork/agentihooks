from functools import partial
from typing import Any


def a_unit_cuts_its_tree_without_the_wait(pod: Any, head: str) -> Any:
    with pod.trees.lock:
        # ruleid: lab-tree-cut-skips-the-refresh-wait
        return pod.trees.worktrees.lease(head, True)


def a_unit_cuts_a_private_tree_without_the_wait(trees: Any, head: str, base: str) -> Any:
    with trees.lock:
        # ruleid: lab-tree-cut-skips-the-refresh-wait
        return trees.worktrees.own(head, base)


def a_unit_fetches_its_base_without_the_wait(pod: Any, base: str) -> Any:
    with pod.trees.lock:
        # ruleid: lab-tree-cut-skips-the-refresh-wait
        return pod.trees.worktrees.mirror.fetch(base)


def a_unit_leases_its_tree_through_the_wait(pod: Any, head: str) -> Any:
    # ok: lab-tree-cut-skips-the-refresh-wait
    return pod.trees.shared(head)


def a_unit_holds_its_base_through_the_wait(pod: Any, base: str) -> Any:
    # ok: lab-tree-cut-skips-the-refresh-wait
    return pod.trees.hold(base)


def the_wait_takes_the_cut_as_a_call_to_run(trees: Any, head: str) -> Any:
    # ok: lab-tree-cut-skips-the-refresh-wait
    return trees._cut(partial(trees.worktrees.lease, head, True))


def a_graded_commit_is_fetched_through_a_mirror_alias(pod: Any, sha: str) -> Any:
    mirror = pod.trees.worktrees.mirror
    with pod.trees.lock:
        # ruleid: lab-tree-cut-skips-the-refresh-wait
        return mirror.fetch(sha)


def a_unit_cuts_its_tree_through_a_worktrees_alias(pod: Any, head: str) -> Any:
    worktrees = pod.trees.worktrees
    with pod.trees.lock:
        # ruleid: lab-tree-cut-skips-the-refresh-wait
        return worktrees.lease(head, True)


def a_graded_commit_asks_the_mirror_once_through_the_trees(pod: Any, sha: str) -> Any:
    mirror = pod.trees.worktrees.mirror
    # ok: lab-tree-cut-skips-the-refresh-wait
    return pod.trees.hold(sha, 0), mirror.store
