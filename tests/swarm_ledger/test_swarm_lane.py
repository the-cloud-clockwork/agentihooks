import uuid
from typing import Any

import pytest

from scripts.feature_checks import swarm_lane_read
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger, ledger_phase_cli, ledger_swarm_lane, new_ledger
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger.api import schemas
from scripts.tick.steps.review import review_task
from tests.swarm_ledger import legacy_page
from tests.swarm_ledger import test_artifact_lifecycle as lifecycle

SLUG = "swarm-lane-proof"
MASTER = "master@abcdef-0001"
ENGINEER = "engineer@abcdef-0002"
REFUSED = ("engineer@abcdef-0002", "ci@abcdef-0003", "planner@abcdef-0004", "swarm", "dispatcher")
PULL = "https://github.com/acme/app/pull/7"
PROPOSE = 'propose the work with agentihooks ledger followup add "<plain words>" and the master decides'

Result = tuple[dict[str, Any], list[str]]


@pytest.fixture(autouse=True)
def lane_ledger(ledger_dir: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "LEDGER_DIR", ledger_dir)
    content = {"title": "Demo", "phases": [{"title": "First"}, {"title": "Second"}]}
    page, stored = legacy_page.paths(SLUG, core)
    stored.unlink(missing_ok=True)
    page.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    add("t1", phase="p1")


def write(kind: str, /, **fields: Any) -> Result:
    op = {"op": kind, "id": uuid.uuid4().hex, **fields}
    core.check_op(op)
    return core.sync(SLUG, ops=[op])


def add(task: str, by: str = MASTER, **fields: Any) -> Result:
    return write("task_add", task=task, title=f"Work {task}", lane="eng", by=by, **fields)


def lane_set(item: str, lane: Any, by: str | None = None) -> Result:
    return write("swarm_lane_set", item=item, lane=lane, **({"by": by} if by else {}))


def row(state: dict[str, Any], item: str) -> dict[str, Any]:
    name, item_id = item.split("/")
    return next(entry for entry in state[name] if entry["id"] == item_id)


def lane_of(task: str) -> int:
    state, _ = core.sync(SLUG)
    return ledger_swarm_lane.effective(row(state, f"tasks/{task}"), state)


def events(state: dict[str, Any], item: str) -> list[tuple[str, str]]:
    found = [e for e in state["_meta"]["events"] if e["kind"] == "swarm lane set" and e["target"] == item]
    return [(event["by"], event["text"]) for event in found]


@pytest.mark.feature("swarm-lane-property")
def test_a_task_with_no_value_reads_lane_1() -> None:
    state, _ = core.sync(SLUG)
    assert "swarm_lane" not in row(state, "tasks/t1")
    assert lane_of("t1") == 1


@pytest.mark.parametrize("item", ["tasks/t1", "phases/p1"])
@pytest.mark.parametrize(("by", "author"), [(None, "operator"), ("operator", "operator"), (MASTER, MASTER)])
@pytest.mark.parametrize("lane", [1, 2, 3])
@pytest.mark.feature("swarm-lane-property")
def test_the_operator_and_a_master_set_a_lane(item: str, by: str | None, author: str, lane: int) -> None:
    state, rejected = lane_set(item, lane, by)
    assert (rejected, row(state, item)["swarm_lane"], lane_of("t1")) == ([], lane, lane)
    assert state["_meta"]["stamps"][f"{item}/swarm_lane"]["by"] == author
    assert events(state, item) == [(author, str(lane))]


@pytest.mark.feature("swarm-lane-property")
def test_a_set_leaves_the_role_lane_alone_and_a_repeat_records_nothing() -> None:
    lane_set("tasks/t1", 2, MASTER)
    state, rejected = write("swarm_lane_set", item="tasks/t1", lane=2)
    assert (rejected, row(state, "tasks/t1")["lane"]) == ([], "eng")
    assert events(state, "tasks/t1") == [(MASTER, "2")]


@pytest.mark.parametrize("item", ["tasks/none", "phases/none"])
@pytest.mark.feature("swarm-lane-property")
def test_a_set_on_an_unknown_item_is_rejected(item: str) -> None:
    assert lane_set(item, 2)[1]


@pytest.mark.parametrize("by", REFUSED)
@pytest.mark.feature("swarm-lane-property")
def test_any_other_author_is_refused_on_every_route(by: str) -> None:
    noun = {"tasks/t1": "task", "phases/p1": "phase"}
    for item, name in noun.items():
        state, rejected = lane_set(item, 2, by)
        assert rejected
        assert f"{by} cannot set a {name} swarm lane: {PROPOSE}" in state["_meta"]["warnings"]
    routes = (
        ("task_update", {"item": "tasks/t1", "fields": {"swarm_lane": 2}}),
        ("phase_update", {"item": "phases/p1", "fields": {"swarm_lane": 2}}),
        ("phase_add", {"phase": "p9", "title": "Later", "swarm_lane": 2}),
        ("phase_append", {"phases": [{"phase": "p9", "title": "Later", "swarm_lane": 2}]}),
    )
    for kind, fields in routes:
        assert write(kind, by=by, **fields)[1], kind
    state, _ = core.sync(SLUG)
    assert [p["id"] for p in state["phases"]] == ["p1", "p2"]
    assert not any("swarm_lane" in entry for entry in (*state["tasks"], *state["phases"]))


@pytest.mark.feature("swarm-lane-property")
def test_a_planner_adds_a_task_without_a_lane_and_is_refused_one_with_it() -> None:
    planner = "planner@abcdef-0004"
    write("phase_append", by=planner, phases=[{"phase": "p3", "title": "Planned"}])
    assert add("t2", by=planner, phase="p3")[1] == []
    state, rejected = add("t3", by=planner, phase="p3", swarm_lane=2)
    assert rejected
    assert [task["id"] for task in state["tasks"]] == ["t1", "t2"]


@pytest.mark.parametrize("lane", [0, 4, "2", "two", True, 2.0, None])
@pytest.mark.feature("swarm-lane-property")
def test_only_1_2_and_3_are_lanes(lane: Any) -> None:
    routes = (
        ("swarm_lane_set", {"item": "tasks/t1", "lane": lane}),
        ("task_add", {"task": "t9", "title": "Work", "lane": "eng", "swarm_lane": lane}),
        ("task_update", {"item": "tasks/t1", "fields": {"swarm_lane": lane}}),
        ("phase_add", {"phase": "p9", "title": "Later", "swarm_lane": lane}),
        ("phase_update", {"item": "phases/p1", "fields": {"swarm_lane": lane}}),
    )
    for kind, fields in routes:
        with pytest.raises(ValueError, match="^swarm_lane must be 1, 2 or 3$"):
            core.check_op({"op": kind, "id": "x", "by": MASTER, **fields})


@pytest.mark.parametrize(
    "fields", [{"item": "plans/x"}, {"item": "tasks/t1", "by": ""}, {"item": "tasks/t1", "more": 1}]
)
@pytest.mark.feature("swarm-lane-property")
def test_a_malformed_set_is_refused(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="^swarm_lane_set takes an id, an item"):
        core.check_op({"op": "swarm_lane_set", "id": "x", "lane": 2, **fields})


@pytest.mark.feature("swarm-lane-property")
def test_a_stored_lane_outside_the_three_is_refused_when_the_ledger_is_read() -> None:
    state, _ = core.sync(SLUG)
    for name in ("tasks", "phases"):
        doc = core.normalize({key: value for key, value in state.items() if key != "_meta"})
        doc[name][0]["swarm_lane"] = 4
        with pytest.raises(ValueError, match="swarm_lane must be 1, 2 or 3"):
            core.validate(doc)


@pytest.mark.feature("swarm-lane-property")
def test_a_master_sets_the_lane_through_the_task_and_phase_writes() -> None:
    write("task_update", by=MASTER, item="tasks/t1", fields={"swarm_lane": 3})
    write("phase_update", by=MASTER, item="phases/p1", fields={"swarm_lane": 2})
    write("phase_add", by=MASTER, phase="p8", title="Added later", swarm_lane=2)
    write("phase_append", by=MASTER, phases=[{"phase": "p9", "title": "Appended", "swarm_lane": 3}])
    state, _ = add("t2", swarm_lane=2)
    wanted = {"tasks/t1": 3, "phases/p1": 2, "phases/p8": 2, "phases/p9": 3, "tasks/t2": 2}
    assert {item: row(state, item)["swarm_lane"] for item in wanted} == wanted
    for item, lane in wanted.items():
        assert events(state, item) == [(MASTER, str(lane))]
        assert state["_meta"]["stamps"][f"{item}/swarm_lane"]["by"] == MASTER


@pytest.mark.feature("swarm-lane-property")
def test_a_phase_value_reaches_its_tasks_and_one_added_later() -> None:
    lane_set("phases/p1", 2)
    add("t2", phase="p1")
    add("t3", phase="p2")
    assert [lane_of(task) for task in ("t1", "t2", "t3")] == [2, 2, 1]


@pytest.mark.feature("swarm-lane-property")
def test_a_task_value_wins_over_its_phase() -> None:
    lane_set("phases/p1", 2)
    lane_set("tasks/t1", 1)
    assert lane_of("t1") == 1


def review_of(pull: str = PULL) -> str:
    state, _ = core.sync(SLUG)
    task = review_task("pr", {"url": pull}, state)
    assert write("task_add", by="swarm", **task)[1] == []
    return task["task"]


@pytest.mark.feature("swarm-lane-property")
def test_a_review_task_reads_the_lane_of_the_task_it_reviews() -> None:
    write("task_update", by=MASTER, item="tasks/t1", fields={"pr_url": PULL})
    review = review_of()
    assert lane_of(review) == 1
    lane_set("phases/p1", 2)
    assert lane_of(review) == 2
    write("task_update", by=MASTER, item="tasks/t1", fields={"phase": "p2"})
    assert lane_of(review) == 1
    lane_set("tasks/t1", 3)
    assert lane_of(review) == 3
    lane_set(f"tasks/{review}", 2)
    assert lane_of(review) == 2


@pytest.mark.feature("swarm-lane-property")
def test_a_review_task_of_no_swarm_task_reads_lane_1() -> None:
    assert lane_of(review_of()) == 1


@pytest.mark.feature("swarm-lane-property")
def test_only_a_review_task_follows_the_task_its_text_names() -> None:
    lane_set("tasks/t1", 3)
    add("t2", description="Follow the work. Author task t1.")
    assert lane_of("t2") == 1


@pytest.mark.feature("swarm-lane-property")
def test_a_follow_up_on_a_lane_2_task_reads_lane_1() -> None:
    lane_set("tasks/t1", 2)
    state, rejected = add("f1", phase="p1", follow_up=True, description="Found on t1")
    assert (rejected, "swarm_lane" in row(state, "tasks/f1"), lane_of("f1")) == ([], False, 1)


@pytest.mark.feature("swarm-lane-property")
def test_the_operation_schemas_take_the_lane() -> None:
    ops: tuple[dict[str, Any], ...] = (
        {"op": "swarm_lane_set", "id": "x", "item": "phases/p1", "lane": 2},
        {"op": "task_add", "id": "x", "by": MASTER, "task": "t", "title": "Work", "lane": "eng", "swarm_lane": 2},
        {"op": "phase_add", "id": "x", "by": MASTER, "phase": "p", "title": "Later", "swarm_lane": 2},
    )
    for op in ops:
        assert schemas.mismatched_field(schemas.operation_schema(op["op"]), op) is None
    assert schemas.mismatched_field(schemas.operation_schema("swarm_lane_set"), {**ops[0], "lane": 4}) == "lane"
    assert schemas.mismatched_field(schemas.operation_schema("task_add"), {**ops[1], "swarm_lane": "2"}) == "swarm_lane"
    assert schemas.target(ops[0]) == "phases/p1"


def phase_command(*argv: str) -> tuple[str, dict[str, Any]]:
    return ledger_phase_cli.operation(ledger.build_parser().parse_args(["phase", *argv]))


@pytest.mark.feature("swarm-lane-property")
def test_the_command_line_adds_and_sets_the_lane() -> None:
    commands = lifecycle.TestCommands()
    assert commands.run(["task", "add", "c9", "Fix", "--swarm-lane", "2"])["swarm_lane"] == 2
    assert "swarm_lane" not in commands.run(["task", "add", "c9", "Fix"])
    assert commands.run(["task", "set", "c9", "swarm_lane=3"])["fields"] == {"swarm_lane": 3}
    assert phase_command("add", "p2", "Second", "--swarm-lane", "2")[1]["swarm_lane"] == 2
    assert "swarm_lane" not in phase_command("add", "p2", "Second")[1]
    assert phase_command("set", "p2", "swarm_lane=3")[1]["fields"] == {"swarm_lane": 3}


@pytest.mark.parametrize("value", ["0", "4", "two", ""])
@pytest.mark.feature("swarm-lane-property")
def test_the_command_line_refuses_another_lane(value: str) -> None:
    commands = lifecycle.TestCommands()
    with pytest.raises(SystemExit, match="^swarm_lane must be 1, 2 or 3$"):
        commands.run(["task", "set", "c9", f"swarm_lane={value}"])
    with pytest.raises(SystemExit, match="^swarm_lane must be 1, 2 or 3$"):
        phase_command("set", "p2", f"swarm_lane={value}")
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["phase", "add", "p2", "Second", "--swarm-lane", value or "x"])


@pytest.mark.feature("swarm-lane-property")
def test_task_set_names_the_pair_for_the_add_flag() -> None:
    with pytest.raises(SystemExit, match="--swarm-lane: use swarm_lane=1, 2 or 3"):
        lifecycle.TestCommands().run(["task", "set", "c9", "state=open", "--swarm-lane", "2"])


@pytest.mark.feature("swarm-lane-property")
@pytest.mark.parametrize("fault", ["", "takes any author", "takes any lane", "forgets the phase", "forgets the review"])
def test_the_registered_check_passes_and_fails_once_the_lane_breaks(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert fresh_proof.CHECKS["swarm-lane-read"] is swarm_lane_read.reads
    if fault == "takes any author":
        monkeypatch.setattr(ledger_swarm_lane, "refusal", lambda *_: "")
    if fault == "takes any lane":
        monkeypatch.setattr(ledger_swarm_lane, "check_fields", lambda _: None)
    if fault == "forgets the phase":
        monkeypatch.setattr(ledger_swarm_lane, "effective", lambda task, _: task.get("swarm_lane", 1))
    if fault == "forgets the review":
        monkeypatch.setattr(ledger_swarm_lane, "_reviewed", lambda *_: None)
    assert swarm_lane_read.reads() is (fault == "")
