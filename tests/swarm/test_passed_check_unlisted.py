"""A landed fix closes on its passed receipt once dev registers the check, though the running build lists it nowhere."""

import json
from typing import Any

import pytest

from scripts.feature_checks import passed_check_closes_unlisted
from scripts.swarm import fresh_proof, linked_issues
from scripts.swarm_ledger import ledger_alerts, ledger_tasks
from tests.swarm.test_close_reads_github_unlocked import COMMIT, Closing, closing
from tests.swarm.test_fresh_proof import redis
from tests.swarm.test_merge_refusal_kept import Play
from tests.swarm.test_ready import merging
from tests.swarm.test_tests_only_proof import proof
from tests.swarm_ledger.test_task_update_narrow_write import LARGE

_fixture = closing, merging, proof
pytestmark = pytest.mark.unit
CHECK = "registered-by-a-newer-build"
MISSING = "gh: Not Found (HTTP 404)"
SILENT = "gh: timed out"
GOOD = {"passed": True, "check": CHECK, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
TASK = {"id": "t2", "change": "fix", "pr_url": COMMIT, fresh_proof.FIELD: CHECK}
FORGED = [
    {"passed": False},
    {"check": "another-check"},
    {"pr_url": COMMIT[:-1] + "0"},
    {"started_ms": 1},
]
FORGED_NAMES = ["failed", "another-check", "another-landing", "older-session"]


@pytest.fixture(autouse=True)
def unlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    def served(kept_s: float = 0.0) -> frozenset[str]:
        return frozenset({"an-older-check"})

    monkeypatch.setattr(fresh_proof, "ON_DEV", {})
    monkeypatch.setattr(fresh_proof, "served", served)


@pytest.fixture
def waiting(closing: Closing, proof: dict[str, Any]) -> Closing:  # noqa: F811
    """A fix that changed product code, so nothing but its receipt closes it, naming a check only dev registers."""
    proof["files"].append({"filename": "scripts/product.py"})
    closing.mark(fresh_check=CHECK)
    return closing


def receive(store: Any, **fields: Any) -> None:
    store.hset(fresh_proof.RECEIPTS, f"{LARGE}/t2", json.dumps({**GOOD, **fields}))


def state(closing: Closing) -> str:  # noqa: F811
    return closing.repository.read(LARGE, "tasks/t2")["tasks"][0]["state"]


def warned(reply: dict[str, Any]) -> str:
    return " ".join(reply["_meta"]["warnings"])


@pytest.mark.feature("passed-check-closes-unlisted")
def test_a_passed_receipt_closes_the_fix_before_the_ledger_lists_its_check(waiting: Closing) -> None:
    receive(waiting.store)
    assert waiting.close()["rejected"] == []
    assert state(waiting) == "done"
    assert waiting.reads and not any(waiting.reads)


@pytest.mark.feature("passed-check-closes-unlisted")
def test_a_passed_receipt_closes_the_fix_while_the_ledger_service_is_silent(
    waiting: Closing, monkeypatch: pytest.MonkeyPatch
) -> None:
    def silent(kept_s: float = 0.0) -> None:
        return None

    monkeypatch.setattr(fresh_proof, "served", silent)
    receive(waiting.store)
    assert waiting.close()["rejected"] == []
    assert state(waiting) == "done"
    assert not any(waiting.reads)


@pytest.mark.feature("passed-check-closes-unlisted")
def test_the_rule_outside_the_lock_closes_on_the_receipt_and_asks_only_dev(waiting: Closing) -> None:
    def landing(task: dict[str, Any]) -> None:
        pytest.fail("the landing was asked about though the receipt passed")

    receive(waiting.store)
    assert fresh_proof.require(waiting.store, LARGE, TASK, landing=landing) == ""


@pytest.mark.feature("passed-check-closes-unlisted")
def test_a_fix_without_a_receipt_stays_refused(waiting: Closing) -> None:
    reply = waiting.close()
    assert len(reply["rejected"]) == 1 and state(waiting) != "done"
    assert fresh_proof.UNBUILT in warned(reply)


@pytest.mark.feature("passed-check-closes-unlisted")
@pytest.mark.parametrize("forged", FORGED, ids=FORGED_NAMES)
def test_a_receipt_that_shows_something_else_stays_refused(waiting: Closing, forged: dict[str, Any]) -> None:
    receive(waiting.store, **forged)
    reply = waiting.close()
    assert len(reply["rejected"]) == 1 and state(waiting) != "done"
    assert fresh_proof.UNBUILT in warned(reply)


@pytest.mark.feature("passed-check-closes-unlisted")
def test_a_check_dev_does_not_hold_stays_refused_with_its_text(waiting: Closing, proof: dict[str, Any]) -> None:  # noqa: F811
    proof["contents"] = MISSING
    receive(waiting.store)
    reply = waiting.close()
    assert len(reply["rejected"]) == 1 and state(waiting) != "done"
    assert f"{CHECK} {fresh_proof.NOWHERE}" in warned(reply)


@pytest.mark.feature("passed-check-closes-unlisted")
@pytest.mark.parametrize("check", ["", None])
def test_a_fix_that_names_no_check_stays_refused_whatever_its_receipt_says(
    monkeypatch: pytest.MonkeyPatch, check: str | None
) -> None:
    def registered(name: str) -> bool:
        return True

    monkeypatch.setattr(fresh_proof, "on_dev", registered)
    store = redis()
    receive(store, check=check)
    text = fresh_proof.require(store, LARGE, {**TASK, fresh_proof.FIELD: check}, landing=lambda task: None)
    assert text.startswith(f"a fix {fresh_proof.NAMELESS}") and fresh_proof.LISTING in text


@pytest.mark.feature("passed-check-closes-unlisted")
def test_the_locked_rule_asks_nobody_about_a_passed_receipt(waiting: Closing) -> None:
    receive(waiting.store)
    with fresh_proof.landings_kept({}):
        assert f"{fresh_proof.UNBUILT}{fresh_proof.UNSURE}" in ledger_tasks.fresh_refusal(LARGE, TASK)
    assert waiting.reads == []


@pytest.mark.feature("passed-check-closes-unlisted")
def test_a_silent_github_refuses_without_an_alert_and_the_next_close_asks_again(
    waiting: Closing,
    proof: dict[str, Any],  # noqa: F811
) -> None:
    proof["contents"] = SILENT
    receive(waiting.store)
    reply = waiting.close()
    assert len(reply["rejected"]) == 1 and state(waiting) != "done"
    assert fresh_proof.UNSURE in warned(reply) and ledger_alerts.awaits_build(warned(reply))
    proof["contents"] = ""
    assert waiting.close()["rejected"] == []


@pytest.mark.feature("passed-check-closes-unlisted")
def test_the_merge_pass_asks_again_after_a_refusal_given_while_github_was_silent(
    merging: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        return []

    monkeypatch.setattr(linked_issues, "settle", settle)
    play = Play(merging, monkeypatch)
    play.prove()
    play.refusal = f"ledger sw refused: a fix {fresh_proof.NAMELESS}: {CHECK} {fresh_proof.UNBUILT}{fresh_proof.UNSURE}"
    play.run()
    play.refusal = ""
    assert play.run() == ["task t1 done, a fresh session showed its fix"]
    assert play.closes == ["t1"] * 2


@pytest.mark.feature("passed-check-closes-unlisted")
def test_the_session_check_fails_once_the_list_decides_or_dev_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["passed-check-closes-unlisted"] is passed_check_closes_unlisted.holds
    assert passed_check_closes_unlisted.holds()
    for answer in (True, False, None):
        with monkeypatch.context() as broken:
            broken.setattr(fresh_proof, "on_dev", lambda check, answer=answer: answer)
            broken.setattr(fresh_proof, "kept_on_dev", lambda check, answer=answer: answer)
            assert not passed_check_closes_unlisted.holds()
