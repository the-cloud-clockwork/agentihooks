"""A fix naming a check dev does not register is told the name is wrong; one the services lack waits without an alert."""

import time
from typing import Any

import pytest

from scripts.feature_checks import wrong_check_name
from scripts.swarm import fresh_proof
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_tasks
from tests.swarm.test_cli import env, run
from tests.swarm.test_close_reads_github_unlocked import COMMIT, Closing, closing
from tests.swarm.test_done_direct_fix import AGENT, WAITING, held, landed
from tests.swarm.test_done_direct_fix import COMMIT as COMMIT_ON_DEV
from tests.swarm.test_fresh_proof import redis
from tests.swarm.test_landed_unknown_check_waits import NEW, registrations
from tests.swarm.test_tests_only_proof import proof
from tests.swarm_ledger.test_task_update_narrow_write import LARGE

_fixture = closing, env, landed, proof
LISTING = "agentihooks ledger fresh-checks"
MISSING = "gh: Not Found (HTTP 404)"
QUIET = "is not in this build yet"
WRONG = "panel-clas-counts"
NEAR = [f"panel-counts-{number}" for number in range(6)]
TASK = {"id": "t-other-words", "title": "Nothing shared", "change": "fix"}


@pytest.fixture(autouse=True)
def forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh_proof, "ON_DEV", {}, raising=False)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The paths asked of a GitHub whose dev registers none of the names."""
    paths: list[str] = []

    def read(path: str) -> Any:
        paths.append(path)
        raise SwarmError(MISSING)

    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(fresh_proof, "served", lambda kept_s=0: frozenset[str]())
    monkeypatch.setattr(
        fresh_proof, "CHECKS", dict.fromkeys([*NEAR, *(f"made-up-{number}" for number in range(800))], lambda: True)
    )
    return paths


def refused(check: str) -> str:
    return fresh_proof.require(redis(), "probe", {**TASK, "fresh_check": check}, landing=lambda task: None)


@pytest.mark.feature("wrong-check-name-refused")
def test_a_wrong_name_is_refused_with_five_near_names_and_the_command(asked: list[str]) -> None:
    text = refused(WRONG)
    assert text.startswith(f"a fix {fresh_proof.NAMELESS}")
    assert WRONG in text and LISTING in text and QUIET not in text
    assert [name for name in NEAR if name in text] == NEAR[:5]
    assert "made-up" not in text
    assert len(text) < 600
    assert asked == [
        "repos/the-cloud-clockwork/agentihooks/contents/scripts/feature_checks/registered/panel_clas_counts.py?ref=dev"
    ]


@pytest.mark.feature("wrong-check-name-refused")
@pytest.mark.parametrize("check", ["panel_clas_counts", "../panel", "panel counts"])
def test_a_text_no_check_can_be_named_is_wrong_and_asks_nobody(asked: list[str], check: str) -> None:
    text = refused(check)
    assert LISTING in text and QUIET not in text
    assert asked == []


@pytest.mark.feature("wrong-check-name-refused")
def test_an_answer_of_github_is_asked_again_only_once_it_is_old(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    refused(WRONG)
    refused(WRONG)
    assert len(asked) == 1
    later = time.monotonic() + 301
    monkeypatch.setattr(fresh_proof.time, "monotonic", lambda: later)
    refused(WRONG)
    assert len(asked) == 2


@pytest.mark.feature("wrong-check-name-refused")
@pytest.mark.parametrize(
    ("answer", "alerts", "quiet"),
    [(MISSING, 1, False), ("", 0, True), ("gh: timed out", 0, True)],
    ids=["registered-nowhere", "on-dev", "unanswered"],
)
@pytest.mark.parametrize("link", [COMMIT, "https://github.com/o/r/pull/7"], ids=["commit", "pull"])
def test_only_a_wrong_name_raises_an_alert_and_dev_is_asked_before_the_lock(
    closing: Closing, proof: dict[str, Any], answer: str, alerts: int, quiet: bool, link: str
) -> None:
    proof["files"].append({"filename": "scripts/product.py"})
    proof["contents"] = answer
    closing.mark(fresh_check=WRONG)
    reply = closing.close(link)
    assert len(reply["rejected"]) == 1
    assert any("/contents/" in path for path in proof["reads"])
    assert not any(closing.reads)
    document = closing.repository.export_document(LARGE)
    assert next(task for task in document["tasks"] if task["id"] == "t2")["state"] != "done"
    raised = [alert["text"] for alert in document.get("alerts", []) if alert.get("item") == "tasks/t2"]
    assert len(raised) == alerts
    assert all(WRONG in text and LISTING in text for text in raised)
    assert any(QUIET in text for text in reply["_meta"]["warnings"]) is quiet


@pytest.mark.feature("wrong-check-name-refused")
def test_the_locked_rule_never_asks_dev(closing: Closing) -> None:
    task = {"id": "t2", "change": "fix", "pr_url": "https://github.com/o/r/pull/7", "fresh_check": WRONG}
    assert QUIET in ledger_tasks.fresh_refusal(LARGE, task)
    assert closing.reads == []


@pytest.mark.feature("wrong-check-name-refused")
@pytest.mark.parametrize("on_dev", [True, False, None])
def test_a_check_another_commit_put_on_dev_releases_its_agent_to_the_wait(
    landed: Any, monkeypatch: pytest.MonkeyPatch, on_dev: bool | None
) -> None:
    _, rows, _ = landed
    rows.rows["t1"][fresh_proof.FIELD] = NEW
    registrations(monkeypatch, "different-check", on_dev=bool(on_dev))
    if on_dev is None:
        monkeypatch.setattr(fresh_proof, "on_dev", lambda check: None)
    assert run("sw", "done", "--commit", COMMIT_ON_DEV) == (0 if on_dev else 1)
    assert held(rows) == (WAITING if on_dev else ("claimed", AGENT, "", ""))


@pytest.mark.feature("wrong-check-name-refused")
def test_the_session_check_fails_once_wrong_and_newer_names_are_told_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["wrong-check-name-refused"] is wrong_check_name.holds
    assert wrong_check_name.holds()
    for answer in (True, False, None):
        with monkeypatch.context() as broken:
            broken.setattr(fresh_proof, "on_dev", lambda check, answer=answer: answer)
            assert not wrong_check_name.holds()
