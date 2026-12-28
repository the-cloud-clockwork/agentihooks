import json
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm import store as swarm_store
from scripts.swarm.store import SwarmError
from tests.helpers.seat import SLUG
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, CHECK, COMMIT, WAITING, held, landed, seat_state, turn

_fixture = env, landed
NEW = "only-in-landed-commit"


def registrations(monkeypatch: pytest.MonkeyPatch, name: str, status: str = "added") -> list[str]:
    asked: list[str] = []

    def read(path: str) -> Any:
        asked.append(path)
        if "/commits?" in path:
            return []
        if "/commits/" in path:
            return {
                "files": [
                    {"filename": "scripts/product.json", "status": "modified"},
                    {"filename": f"scripts/feature_checks/registered/{name.replace('-', '_')}.py", "status": status},
                ]
            }
        pytest.fail(f"unexpected GitHub read: {path}")

    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(fresh_proof, "served", lambda kept_s=0: frozenset({CHECK}))
    return asked


@pytest.mark.feature("landed-unknown-check-waits")
@pytest.mark.parametrize("old_service", [False, True], ids=["current-rule", "older-service"])
def test_a_commit_only_check_releases_its_agent_and_still_needs_its_receipt(
    landed: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], old_service: bool
) -> None:
    store, rows, _ = landed
    rows.rows["t1"][fresh_proof.FIELD] = NEW
    registrations(monkeypatch, NEW)
    if old_service:
        write = rows.update_task

        def older(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
            if fields.get("state") == "done":
                raise SwarmError(f"a fix {fresh_proof.NAMELESS}: set fresh_check= one of older-checks")
            return write(slug, task_id, fields, **guards)

        monkeypatch.setattr(rows, "update_task", older)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert held(rows) == WAITING
    assert seat_state(store) == "finished"
    assert store.claimant(SLUG, "t1") is None
    if old_service:
        monkeypatch.setattr(rows, "update_task", write)
    assert turn(store, rows) == []
    assert held(rows) == WAITING
    pending = json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))
    assert (pending["check"], pending["pr_url"]) == (NEW, COMMIT)
    receipt = {"passed": True, "check": NEW, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps({**receipt, "passed": False}))
    assert turn(store, rows) == []
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))
    assert turn(store, rows) == ["task t1 done, a fresh session showed its fix"]
    assert held(rows) == ("done", "", "", COMMIT)


@pytest.mark.feature("landed-unknown-check-waits")
@pytest.mark.parametrize(("registered", "status"), [("different-check", "added"), (NEW, "removed")])
def test_a_name_absent_from_the_landing_keeps_its_agent_even_with_a_receipt(
    landed: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], registered: str, status: str
) -> None:
    store, rows, _ = landed
    rows.rows["t1"][fresh_proof.FIELD] = NEW
    registrations(monkeypatch, registered, status)
    receipt = {"passed": True, "check": NEW, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert fresh_proof.NAMELESS in capsys.readouterr().err
    assert held(rows) == ("claimed", AGENT, "", "")
    assert seat_state(store) == "working"
    assert not store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1")


@pytest.mark.feature("landed-unknown-check-waits")
def test_a_check_known_to_both_registries_keeps_the_existing_wait(
    landed: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, rows, _ = landed
    registrations(monkeypatch, CHECK)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert held(rows) == WAITING
    assert turn(store, rows) == []


@pytest.mark.feature("landed-unknown-check-waits")
def test_landing_registrations_are_gathered_before_the_ledger_rule_runs(
    landed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, rows, _ = landed
    task = {**rows.rows["t1"], fresh_proof.FIELD: NEW, "pr_url": COMMIT}
    asked = registrations(monkeypatch, NEW)
    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: store)
    gathered = fresh_proof.ask_landings(SLUG, [task])
    before = len(asked)
    with fresh_proof.landings_kept(gathered):
        refusal = fresh_proof.require(store.redis, SLUG, task, landing=fresh_proof.kept_landing)
        assert fresh_proof.WAITS.format(check=NEW) in refusal
        assert len(asked) == before
    assert before > 0
