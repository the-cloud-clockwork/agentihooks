"""A passing receipt of a fix, and the note its proof removed, hold against a session that read the fix as pending."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof, lab_start_check
from tests.swarm.test_fresh_proof import PR, fix, noted, redis

CHECK = "fresh-receipt-rule"
LIVE_MS = 1_000
KEPT = {"slug": "s", "task": "t1", "check": CHECK, "pr_url": PR, "session": "old", "started_ms": 2, "published_ms": 1}


@pytest.fixture(autouse=True)
def release(monkeypatch: pytest.MonkeyPatch) -> None:
    def runtime(root: Path, run: Any = None) -> fresh_proof.Runtime:
        return fresh_proof.Runtime("o/r", "a" * 40, LIVE_MS)

    monkeypatch.setattr(fresh_proof, "runtime", runtime)
    monkeypatch.setattr(fresh_proof, "contains", lambda *_: True)
    monkeypatch.setattr(fresh_proof.profile_chain, "bundle_roots", lambda state: [])


def start(store: Any, session: str, started_ms: int = LIVE_MS + 1) -> list[dict[str, Any]]:
    return fresh_proof.record(store, session, "startup", started_ms)


def answering(monkeypatch: pytest.MonkeyPatch, *answers: Callable[[], bool]) -> list[int]:
    """Each run of the check takes the next answer; the list holds how many are left."""
    waiting, left = iter(answers), [len(answers)]

    def check() -> bool:
        left[0] -= 1
        return next(waiting)()

    monkeypatch.setitem(fresh_proof.CHECKS, CHECK, check)
    return left


def fails() -> bool:
    return False


def cannot_tell() -> bool:
    raise lab_start_check.CannotTell("no cluster login")


def receipt(store: Any) -> dict[str, Any]:
    return json.loads(store.hget(fresh_proof.RECEIPTS, "s/t1"))


def before_the_next_write(monkeypatch: pytest.MonkeyPatch, store: Any, act: Callable[[], object]) -> None:
    """Run act once between what the next step of the store read and what it writes."""
    records = store.server.records()
    commit, waiting = records.commit, [act]

    def held(step: Any) -> None:
        if waiting:
            waiting.pop()()
        commit(step)

    monkeypatch.setattr(records, "commit", held)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("late", [fails, cannot_tell])
@pytest.mark.parametrize("moment", ["while the check runs", "between the read and the write"])
def test_a_later_answer_that_is_no_pass_leaves_the_passing_receipt_and_no_build_note(
    monkeypatch: pytest.MonkeyPatch, late: Callable[[], bool], moment: str
) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())

    def passes_first() -> None:
        [passing] = start(store, "first")
        assert passing["passed"] is True

    def answers_late() -> bool:
        if moment == "while the check runs":
            passes_first()
        else:
            before_the_next_write(monkeypatch, store, passes_first)
        return late()

    left = answering(monkeypatch, answers_late, lambda: True)
    assert start(store, "second") == []
    assert left == [0]
    assert (receipt(store)["session"], receipt(store)["passed"]) == ("first", True)
    assert noted(store) == {}
    assert store.hlen(fresh_proof.PENDING) == 0
    assert fresh_proof.require(store, "s", fix()) == ""


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_session_too_early_to_prove_a_fix_notes_no_build_once_another_proved_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())
    answering(monkeypatch, lambda: True)
    before_the_next_write(monkeypatch, store, lambda: start(store, "first"))
    assert start(store, "early", LIVE_MS) == []
    assert receipt(store)["session"] == "first"
    assert noted(store) == {}


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("earlier", [{"pr_url": f"{PR}0"}, {"check": "feature-restriction"}, {"passed": False}])
def test_a_failed_answer_replaces_every_receipt_but_a_pass_of_its_landing_and_check(
    monkeypatch: pytest.MonkeyPatch, earlier: dict[str, Any]
) -> None:
    store = redis()
    store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps({**KEPT, "passed": True, **earlier}))
    fresh_proof.require(store, "s", fix())
    answering(monkeypatch, cannot_tell)
    [written] = start(store, "second")
    assert receipt(store) == written
    assert (written["passed"], written["cannot_tell"], written["pr_url"]) == (False, "no cluster login", PR)
    assert noted(store)["s/t1"]["pr_url"] == PR
    assert store.hlen(fresh_proof.PENDING) == 1


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_second_pass_is_written_over_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())

    def passes_after_the_first() -> bool:
        start(store, "first")
        return True

    answering(monkeypatch, passes_after_the_first, lambda: True)
    [written] = start(store, "second")
    assert receipt(store) == written
    assert (written["session"], written["passed"]) == ("second", True)
    assert noted(store) == {}


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("fault", ["always written", "never written"])
def test_the_registered_check_fails_once_a_late_no_replaces_the_pass_or_no_answer_is_written(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import passing_receipt_kept

    assert fresh_proof.CHECKS["passing-receipt-kept"] is passing_receipt_kept.kept
    assert passing_receipt_kept.kept() is True

    def written(store: Any, name: str, key: str, entry: dict[str, Any], value: dict[str, Any]) -> bool:
        if fault == "always written":
            store.hset(name, key, json.dumps(value))
        return fault == "always written"

    monkeypatch.setattr(fresh_proof, "_unless_proven", written)
    assert passing_receipt_kept.kept() is False
