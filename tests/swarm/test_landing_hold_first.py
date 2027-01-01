"""A landing reads the stop of landings before it touches the worktree, and again right before its push."""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import blocker_window
from hooks.hook_manager import BlockAction
from scripts.swarm import landing, landing_stop, panic, publish
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from tests.swarm.test_landing import Bench, bench, git
from tests.swarm.test_landing_stop import LATE, NOW, SLUG, TASK, clock, late, stop, store

__all__ = ["bench", "clock", "late", "store"]

pytestmark = pytest.mark.unit


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the read of the stop right before each push answers; the other guards of a typed push stand aside."""
    seen: list[str] = []

    def guards(payload: dict[str, Any]) -> None:
        seen.append(blocker_window.checked(payload) or "")
        if seen[-1]:
            raise BlockAction(seen[-1])

    monkeypatch.setattr(landing, "_check_shell_guards", guards)
    monkeypatch.setattr(landing.gate_entry, "main", lambda *args, **options: 0)
    monkeypatch.setattr(publish, "gate_python", lambda primary: sys.executable)
    return seen


def land(bench: Bench) -> dict[str, Any]:
    row = {"id": TASK, "claimed_by": LATE, "state": "claimed", "branch": "engineer-test"}
    ledger: Any = SimpleNamespace(task=lambda slug, task_id: dict(row))
    return landing.land(SLUG, AgentRecord(LATE, "eng", TASK), str(bench.root.parent / "first"), ledger)


@pytest.mark.feature("landing-hold-before-rebase")
def test_a_held_landing_leaves_the_branch_at_its_published_head(
    store: RedisStore, bench: Bench, late: None, looks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(bench.root)
    git(bench.root, "push", "-q", "origin", "HEAD")
    refs, theirs = git(bench.root, "show-ref", "--head"), bench.move("theirs.txt")
    stop(store)

    with pytest.raises(SwarmError, match=landing_stop.STOPPED):
        land(bench)

    assert git(bench.root, "show-ref", "--head") == refs
    assert git(bench.root, "rev-parse", "HEAD") == git(bench.remote, "rev-parse", "engineer-test")
    assert (bench.dev(), bench.checks(), looks) == (theirs, [], [])


@pytest.mark.feature("landing-hold-before-rebase")
def test_a_landing_panic_mode_holds_leaves_the_branch_at_its_head(
    store: RedisStore, bench: Bench, late: None, looks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(bench.root)
    refs, theirs = git(bench.root, "show-ref", "--head"), bench.move("theirs.txt")
    panic.engage(store, SLUG, "pressed", False, (), NOW)

    with pytest.raises(SwarmError, match="panic mode holds"):
        land(bench)

    assert git(bench.root, "show-ref", "--head") == refs
    assert (bench.dev(), bench.checks(), looks) == (theirs, [], [])


@pytest.mark.feature("landing-hold-before-rebase")
@pytest.mark.parametrize("name", [LATE, TASK])
def test_an_exempt_landing_is_rebased_checked_and_pushed_under_the_stop(
    store: RedisStore, bench: Bench, late: None, looks: list[str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.chdir(bench.root)
    theirs = bench.move("theirs.txt")
    stop(store, name)

    landed = land(bench)

    assert landed["head"] == bench.dev() == git(bench.root, "rev-parse", "HEAD")
    assert git(bench.root, "rev-parse", "HEAD~1") == theirs
    assert [row["head"] for row in bench.checks()] == [landed["head"]]
    assert looks == [""]


@pytest.mark.feature("landing-hold-before-rebase")
def test_a_stop_that_starts_during_the_check_still_holds_the_push(
    store: RedisStore, bench: Bench, late: None, looks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(bench.root)
    before, check = bench.dev(), landing._check  # pyright: ignore[reportPrivateUsage]

    def checked(root: Path, python: str, head: str) -> None:
        check(root, python, head)
        stop(store)

    monkeypatch.setattr(landing, "_check", checked)

    with pytest.raises(SwarmError, match=landing_stop.STOPPED):
        land(bench)

    assert bench.dev() == before
    assert len(looks) == len(bench.checks()) == 1
