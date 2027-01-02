"""A write that names proof fields one by one keeps the other saved ones; a whole proof replaces them."""

from argparse import Namespace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import ledger, ledger_tasks, ports
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.ledger_core import Context
from tests.swarm_ledger.test_task_kinds import SLUG, make_ledger

pytestmark = pytest.mark.unit
LINK = "https://github.com/o/r/issues/7"
HOLDER, SLAVE = "engineer@a1b2c3-0001", "slave@a1b2c3-0003"
SAVED = {"command": "c", "output": "o", "evidence": "e"}
Fields = dict[str, Any]


def task_set(monkeypatch: pytest.MonkeyPatch, *values: str) -> list[Fields]:
    """The operations one task set command sends, each applied to the stored ledger."""
    sent: list[Fields] = []

    def send(args: Any, kind: str, /, **fields: Any) -> None:
        op = {"op": kind, "id": "-".join(values), "by": "swarm", **fields}
        core.check_op(op)
        assert schemas.mismatched_field(schemas.operation_schema(kind), op) is None
        assert core.sync(SLUG, ops=[op])[1] == []
        sent.append(fields)

    monkeypatch.setattr(ledger, "send", send)
    ledger.cmd_task(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "swarm", "task", "set", "t1", *values]))
    return sent


def stored() -> Fields:
    return core.sync(SLUG)[0]["tasks"][0]


def update(task: Fields, by: str, /, **op: Any) -> str:
    op = {"op": "task_update", "id": "u1", "by": by, "item": "tasks/t1", **op}
    ledger_tasks.check(op)
    ctx = Context({"rev": 0, "stamps": {}}, 1)
    ledger_tasks.apply({"phases": [], "tasks": [task]}, op, ctx)
    return "; ".join(ctx.refused)


@pytest.mark.feature("proof-field-kept")
def test_two_proof_fields_set_one_after_the_other_are_both_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    make_ledger([{"task": "t1", "title": "restart the cache", "lane": "eng", "kind": "ops"}])
    task_set(monkeypatch, "proof.output=o")
    task_set(monkeypatch, "proof.command=c")
    assert stored()["proof"] == {"command": "c", "output": "o"}
    task_set(monkeypatch, "proof.output=again")
    assert stored()["proof"] == {"command": "c", "output": "again"}


@pytest.mark.feature("proof-field-kept")
def test_a_whole_proof_replaces_the_saved_one(monkeypatch: pytest.MonkeyPatch) -> None:
    make_ledger([{"task": "t1", "title": "restart the cache", "lane": "eng", "kind": "ops"}])
    task_set(monkeypatch, "proof.output=o", "proof.evidence=e")
    assert task_set(monkeypatch, 'proof={"command":"c"}') == [
        {"item": "tasks/t1", "fields": {"proof": {"command": "c"}}}
    ]
    assert stored()["proof"] == {"command": "c"}


@pytest.mark.feature("proof-field-kept")
def test_a_close_that_names_the_last_missing_field_is_judged_on_the_whole_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_ledger([{"task": "t1", "title": "restart the cache", "lane": "eng", "kind": "ops"}])
    task_set(monkeypatch, "proof.output=o")
    judged: list[Fields] = []
    monkeypatch.setattr(ledger, "resource", lambda *_, **__: stored())
    fresh = SimpleNamespace(unmarked=lambda task: judged.append(task) or "")
    swarm = SimpleNamespace(store=ports.swarm().store, fresh_proof=fresh)
    monkeypatch.setattr(ports, "swarm", lambda: swarm)
    ledger.refuse_unmarked_landing(
        Namespace(slug=SLUG, id="t1"),
        {"fields": {"state": "done", "proof": {"command": "c"}}, "merge": ["proof"]},
    )
    assert judged[0]["proof"] == {"command": "c", "output": "o"}


@pytest.mark.feature("proof-field-kept")
def test_a_close_by_one_field_ends_done_and_its_checks_read_the_whole_proof() -> None:
    task = {"id": "t1", "title": "a", "lane": "eng", "kind": "ops", "state": "claimed", "proof": {"output": "o"}}
    close = {"fields": {"state": "done", "proof": {"command": "c"}}, "merge": ["proof"]}
    asked = ledger_tasks.closed_tasks({"tasks": [task]}, [{"op": "task_update", "item": "tasks/t1", **close}])
    assert asked[0]["proof"] == {"command": "c", "output": "o"}
    assert update(task, HOLDER, **close) == ""
    assert (task["state"], task["proof"]) == ("done", {"command": "c", "output": "o"})


@pytest.mark.feature("proof-field-kept")
def test_a_refuted_close_takes_a_named_field_and_still_refuses_a_sent_judge() -> None:
    said = {"id": "c1", "by": SLAVE, "at": 1, "text": f"Cause refuted: {LINK}"}
    task = {"id": "t1", "title": "a", "lane": "eng", "kind": "troubleshoot", "state": "claimed", "comments": [said]}
    task |= {"claimed_by": HOLDER}
    refuted = {"refuted": "nothing was lost", "evidence": LINK}
    assert update(task, HOLDER, fields={"state": "done", "proof": refuted}) == ""
    assert update(task, HOLDER, fields={"proof": {"output": "o"}}, merge=["proof"]) == ""
    assert task["proof"] == {**refuted, "output": "o", "judged_by": SLAVE}
    assert "judged_by" in update(task, HOLDER, fields={"proof": {"judged_by": HOLDER}}, merge=["proof"])
    assert task["proof"]["judged_by"] == SLAVE


@pytest.mark.parametrize(
    "op",
    [
        {"fields": {"proof": {"output": "o"}}, "merge": "proof"},
        {"fields": {"proof": {"output": "o"}}, "merge": ["watchdog"]},
        {"fields": {"state": "open"}, "merge": ["proof"]},
    ],
)
@pytest.mark.feature("proof-field-kept")
def test_a_marker_that_names_no_sent_proof_is_refused(op: Fields) -> None:
    with pytest.raises(ValueError, match="merge"):
        update({"id": "t1", "proof": dict(SAVED)}, HOLDER, **op)
