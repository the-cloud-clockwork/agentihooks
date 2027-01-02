from typing import Any

import pytest

from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.ledger_core import Context
from tests.swarm_ledger import test_artifact_lifecycle as lifecycle

SEAT = "slave@sw"
SLAVE = "slave@a1b2c3-0002"
OTHER_SLAVE = "slave@a1b2c3-0003"
AGENT = "engineer@a1b2c3-0001"
URL = "https://github.com/o/r/pull/7"
ADD = {"op": "task_add", "id": "t", "by": "master@a1b2c3-0004", "task": "c", "title": "Work", "lane": "eng"}


@pytest.fixture(autouse=True)
def seats(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.swarm import store

    agents = [SimpleNamespace(name=SLAVE, seat=SEAT), SimpleNamespace(name=OTHER_SLAVE, seat="slave-2@sw")]
    monkeypatch.setattr(store, "connect", lambda: SimpleNamespace(agents=lambda slug: agents if slug == "sw" else []))


def release(by: str) -> dict[str, Any]:
    return {"merge_hold": "", "merge_release": {"seat": SEAT, "by": by, "at": 5_000, "url": URL}}


def written(by: str, fields: dict[str, Any], held: str = SEAT) -> tuple[dict[str, Any], list[str]]:
    task = {"id": "t1", "title": "a", "lane": "eng", "kind": "code", "state": "pr", "claimed_by": AGENT}
    doc: dict[str, Any] = {"phases": [], "tasks": [{**task, "merge_hold": held}]}
    op = {"op": "task_update", "id": "u1", "by": by, "item": "tasks/t1", "fields": fields}
    ledger_tasks.check(op)
    ctx = Context({"rev": 0, "stamps": {}}, 1)
    ledger_tasks.apply(doc, op, ctx)
    return doc["tasks"][0], ctx.refused


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    ("by", "name"), [(SLAVE, SLAVE), ("master@a1b2c3-0004", "master@a1b2c3-0004"), ("swarm", "operator")]
)
def test_a_release_clears_the_hold_and_keeps_who_and_when(by: str, name: str) -> None:
    task, refused = written(by, release(name))
    assert refused == []
    assert (task["merge_hold"], task["merge_release"]) == ("", release(name)["merge_release"])


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    ("by", "fields"),
    [
        (AGENT, {"merge_hold": ""}),
        (SLAVE, {"merge_hold": ""}),
        ("master@a1b2c3-0004", {"merge_hold": ""}),
        (AGENT, {"merge_hold": "eng-1@sw"}),
        (AGENT, release(AGENT)),
        (SLAVE, release(OTHER_SLAVE)),
        (OTHER_SLAVE, release(OTHER_SLAVE)),
    ],
)
def test_no_other_write_clears_or_moves_a_standing_hold(by: str, fields: dict[str, Any]) -> None:
    task, refused = written(by, fields)
    assert refused == [
        f"tasks/t1 is held for the word of {SEAT}: only that seat, a master or the operator clears it with agentihooks swarm <slug> merge release <url>"
    ]
    assert task["merge_hold"] == SEAT and "merge_release" not in task


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_store_that_does_not_answer_releases_nothing_for_a_seat(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import store

    def silent() -> None:
        raise store.SwarmError("no answer")

    monkeypatch.setattr(store, "connect", silent)
    assert written(SLAVE, release(SLAVE))[0]["merge_hold"] == SEAT


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_hold_is_set_on_a_task_that_has_none_and_other_fields_still_change() -> None:
    assert written(AGENT, {"merge_hold": SEAT}, held="")[0]["merge_hold"] == SEAT
    assert written(AGENT, {"branch": "b"})[1] == []


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize("value", ["slave", "the slave seat", 3])
def test_a_hold_names_one_seat(value: object) -> None:
    with pytest.raises(ValueError, match="merge_hold"):
        ledger_tasks.check({**ADD, "merge_hold": value})


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize("value", ["now", {}, {"seat": SEAT, "by": SLAVE, "at": "now", "url": URL}])
def test_a_release_names_the_seat_who_when_and_the_pull_request(value: object) -> None:
    op = {"op": "task_update", "id": "u1", "by": SLAVE, "item": "tasks/t1", "fields": {"merge_release": value}}
    with pytest.raises(ValueError, match="merge_release"):
        ledger_tasks.check(op)


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    "bounds",
    [
        {"earliest": "2027-01-02T14:54:00Z", "latest": "2027-01-02T15:03:00Z"},
        {"earliest": "2027-01-02T14:54:00+00:00", "latest": "2027-01-02T15:03:00+00:00"},
    ],
)
def test_a_release_accepts_a_paired_utc_window(bounds: dict[str, str]) -> None:
    from scripts.swarm_ledger import merge_hold

    merge_hold.check({"merge_release": {"seat": SEAT, "by": SLAVE, "at": 1, "url": URL, **bounds}})


@pytest.mark.feature("merge-hold-needs-the-seats-word")
@pytest.mark.parametrize(
    "bounds",
    [
        {"earliest": "2027-01-02T14:54:00Z"},
        {"latest": "2027-01-02T15:03:00Z"},
        {"earliest": "2027-01-02T14:54:00", "latest": "2027-01-02T15:03:00Z"},
        {"earliest": "2027-01-02T14:54:00+01:00", "latest": "2027-01-02T15:03:00Z"},
        {"earliest": "tomorrow", "latest": "2027-01-02T15:03:00Z"},
        {"earliest": "2027-01-02T15:04:00Z", "latest": "2027-01-02T15:03:00Z"},
        {"earliest": 1, "latest": 2},
    ],
)
def test_a_release_rejects_an_incomplete_or_invalid_window(bounds: dict[str, Any]) -> None:
    from scripts.swarm_ledger import merge_hold

    with pytest.raises(ValueError, match="merge_release"):
        merge_hold.check({"merge_release": {"seat": SEAT, "by": SLAVE, "at": 1, "url": URL, **bounds}})


@pytest.mark.feature("merge-hold-needs-the-seats-word")
def test_a_task_is_filed_with_its_hold() -> None:
    op = {**ADD, "merge_hold": SEAT}
    assert schemas.mismatched_field(schemas.operation_schema("task_add"), op) is None
    commands = lifecycle.TestCommands()
    assert commands.run(["task", "add", "c9", "Fix", "--merge-hold", SEAT])["merge_hold"] == SEAT
    assert "merge_hold" not in commands.run(["task", "add", "c9", "Fix"])
