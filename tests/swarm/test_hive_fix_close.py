"""A marked fix closed from a hive, whose login may not write the list of pending checks, waits for its fresh session check,
which the controller's merge pass registers."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest

from scripts.events.bus import StateRefused
from scripts.events.memory import subject_matches
from scripts.feature_checks import hive_fix_close
from scripts.hive import nats_grant, scope
from scripts.storage.errors import NotPermitted, StoreGone
from scripts.swarm import fresh_proof, ready
from scripts.swarm import store as swarm_store
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_tasks
from tests.helpers.seat import SLUG
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, CHECK, COMMIT, WAITING, held, landed, prove, seat_state, turn

_fixture = env, landed
FIELD = f"{SLUG}/t1"
FIX = {"id": "t1", "change": "fix", fresh_proof.FIELD: CHECK, "pr_url": COMMIT}
HIVE = "m1"
PULL = "https://github.com/o/r/pull/9"
PROOFS = {
    "troubleshoot": ("--root-cause", "a stale lock", "--evidence", "the log names it", "--fix", PULL),
    "ops": ("--command", "probe", "--output", "before 3 after 0"),
}


def unsettled(url: str, finished: list[str], view: Any) -> list[str]:
    return []


@contextmanager
def signed_in(store: Any, member: str = "") -> Generator[None]:
    """Run the block as hive ``member``, or as the controller without one: every write is answered as the message server
    answers a login with those grants."""
    claims = nats_grant.member_claims("user", (SLUG,), member=member) if member else nats_grant.controller_claims()
    allow: list[str] = claims["pub"]["allow"]
    records = store.redis.server.records()
    publish = records._publish

    async def granted(messages: list[Any], name: str) -> None:
        for subject, *_ in messages:
            if not any(subject_matches(allowed, subject) for allowed in allow):
                raise StateRefused(f"permissions violation for publish to {subject}")
        await publish(messages, name)

    async def marked() -> None:
        return None

    with (
        patch.object(records, "_publish", granted),
        patch.object(records, "_mark", marked),
        patch.object(scope, "member", return_value=member),
    ):
        yield


@pytest.fixture
def closing(landed: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """The landed fix behind the ledger's own refusal, which connects with the login of the closing machine."""
    store, rows, _ = landed
    written = rows.update_task

    def connect(environ: Any = None) -> Any:
        return store

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        after = {**rows.rows[task_id], **fields}
        if after["state"] == "done" and (refusal := ledger_tasks.fresh_refusal(slug, after)):
            raise SwarmError(refusal)
        return written(slug, task_id, fields, **guards)

    monkeypatch.setattr(swarm_store, "connect", connect)
    monkeypatch.setattr(rows, "update_task", update_task)
    return landed


@pytest.mark.feature("hive-fix-close-waits")
def test_a_fix_closed_from_a_hive_waits_and_the_merge_pass_registers_and_closes_it(
    closing: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    store, rows, _ = closing
    capsys.readouterr()
    with signed_in(store, HIVE):
        assert run("sw", "done", "--commit", COMMIT) == 0, capsys.readouterr().err
    assert held(rows) == WAITING
    assert seat_state(store) == "finished"
    assert store.redis.hget(fresh_proof.PENDING, FIELD) is None

    with signed_in(store):
        assert turn(store, rows) == []
    assert held(rows) == WAITING
    entry = {"slug": SLUG, "task": "t1", "check": CHECK, "pr_url": COMMIT}
    assert json.loads(store.redis.hget(fresh_proof.PENDING, FIELD)) == entry

    prove(store)
    with signed_in(store):
        assert turn(store, rows) == ["task t1 done, a fresh session showed its fix"]
    assert held(rows) == ("done", "", "", COMMIT)


@pytest.mark.feature("hive-fix-close-waits")
def test_a_hive_may_not_write_a_receipt_nor_add_or_remove_a_pending_check(closing: Any) -> None:
    store, _, _ = closing
    fresh_proof.require(store.redis, SLUG, {**FIX, "id": "t2"})
    other = f"{SLUG}/t2"
    kept = store.redis.hgetall(fresh_proof.PENDING)
    with signed_in(store, HIVE):
        for write in (
            lambda: store.redis.hset(fresh_proof.RECEIPTS, FIELD, "{}"),
            lambda: store.redis.hset(fresh_proof.PENDING, FIELD, "{}"),
            lambda: store.redis.hdel(fresh_proof.PENDING, other),
        ):
            with pytest.raises(NotPermitted):
                write()
        assert ledger_tasks.fresh_refusal(SLUG, FIX) == f"tasks/t1 {fresh_proof.WAITS.format(check=CHECK)}"
    assert store.redis.hgetall(fresh_proof.PENDING) == kept
    assert store.redis.hgetall(fresh_proof.RECEIPTS) == {}


@pytest.mark.feature("hive-fix-close-waits")
def test_a_store_that_does_not_answer_is_no_wait_and_a_refused_merge_pass_is_told(closing: Any) -> None:
    store, rows, _ = closing
    with patch.object(fresh_proof, "passed", side_effect=StoreGone("gone")):
        assert ledger_tasks.fresh_refusal(SLUG, FIX).endswith("fresh session receipt could not be read: gone")
    rows.rows["t1"].update(state="open", claimed_by="", awaiting=fresh_proof.FRESH, pr_url=COMMIT)
    with signed_in(store, HIVE), pytest.raises(SwarmError, match="t1 it waits"):
        turn(store, rows)


@pytest.mark.feature("hive-fix-close-waits")
@pytest.mark.parametrize("recorded", [False, True], ids=["given", "recorded"])
@pytest.mark.parametrize("kind", list(PROOFS))
def test_a_fix_closed_from_a_hive_with_its_merged_pull_request_is_registered_by_the_merge_pass(
    closing: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str, recorded: bool
) -> None:
    store, rows, _ = closing
    monkeypatch.setattr(ready.linked_issues, "settle", unsettled)
    rows.rows["t1"].update(kind=kind, **({"pr_url": PULL} if recorded else {}))
    waiting = ("open", "", fresh_proof.FRESH, PULL)
    capsys.readouterr()
    with signed_in(store, HIVE):
        assert run("sw", "done", *PROOFS[kind], *(() if recorded else ("--pr", PULL))) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["pr_url"] == PULL
    assert held(rows) == waiting
    assert seat_state(store) == "finished"
    assert store.redis.hget(fresh_proof.PENDING, FIELD) is None

    with signed_in(store):
        assert turn(store, rows) == []
    assert held(rows) == waiting
    entry = {"slug": SLUG, "task": "t1", "check": CHECK, "pr_url": PULL}
    assert json.loads(store.redis.hget(fresh_proof.PENDING, FIELD)) == entry

    prove(store, PULL)
    with signed_in(store):
        assert turn(store, rows) == ["task t1 done, a fresh session showed its fix"]
    assert held(rows) == ("done", "", "", PULL)


@pytest.mark.feature("hive-fix-close-waits")
@pytest.mark.parametrize(
    ("row", "state", "refusal"),
    [
        ({"kind": "ops", "proof": {"filed": "f1"}}, "OPEN", "it waits for a session"),
        ({"kind": "code"}, "MERGED", "it waits for a session"),
        ({"kind": "ops", fresh_proof.FIELD: "no-such-check"}, "MERGED", "closes only on a registered fresh session"),
    ],
    ids=["unmerged", "code", "unknown-check"],
)
def test_a_pull_request_that_shows_no_landed_fix_of_that_kind_keeps_its_agent(
    closing: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    row: dict[str, Any],
    state: str,
    refusal: str,
) -> None:
    store, rows, _ = closing

    def served(kept_s: float = 0) -> frozenset[str]:
        return frozenset()

    monkeypatch.setattr(fresh_proof, "served", served)
    rows.rows["t1"].update(row)
    rows.pulls[PULL] = PullRequest(state, 1, 1, False)
    capsys.readouterr()
    with signed_in(store, HIVE):
        assert run("sw", "done", *PROOFS["ops"], "--pr", PULL) == 1
    assert refusal in capsys.readouterr().err
    assert held(rows)[:3] == ("claimed", AGENT, "")
    assert seat_state(store) == "working"


@pytest.mark.feature("hive-fix-close-waits")
def test_the_hive_close_check_fails_once_the_close_or_the_merge_pass_registers_nothing() -> None:
    check = fresh_proof.CHECKS["hive-fix-close-waits"]
    assert check()
    with patch.object(ledger_tasks, "fresh_refusal", return_value="its fresh session receipt could not be read"):
        assert not check()
    with patch.object(ledger_tasks, "fresh_refusal", return_value=""):
        assert not check()
    with patch("scripts.swarm.ready._close_fresh", return_value=[]):
        assert not check()

    def committed(row: dict[str, Any], url: str) -> bool:
        return url == hive_fix_close.COMMIT

    def linked(row: dict[str, Any], url: str) -> bool:
        return True

    for landing in (committed, linked):
        with patch.object(ready, "_landed", landing):
            assert not check()
