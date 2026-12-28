"""A task row shows the lane the server answers for the task, and the slave of the front door moves work into a lane."""

from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.swarm import store as swarm_store
from scripts.swarm_ledger.api import routes
from tests.store_double import StoreDouble
from tests.swarm_ledger.ledger_page import (
    PAGE_URL,
    ledger_state,
    loaded,
    open_body,
    section_reply,
    serve_modules,
    shell_html,
)
from tests.swarm_ledger.test_api_v1 import authority_live, live, request, stored
from tests.swarm_ledger.test_freeze_page import browser
from tests.swarm_ledger.test_summary_read import document
from tests.swarm_ledger.test_swarm_lane import PROPOSE, events, lane_ledger, lane_set, row, write
from tests.swarm_ledger.test_swarm_lane_pick import picks

__all__ = ["authority_live", "browser", "lane_ledger", "live"]

FIRST_PAGE = 40
SLAVE, OTHER_SLAVE = "slave@abcdef-0001", "slave@abcdef-0002"


def many_phases() -> dict[str, Any]:
    """More phases than the page loads first, the last one in lane 2, with a task of each source of a lane."""
    phases: list[dict[str, Any]] = [{"id": f"p{n}", "title": f"Phase {n}"} for n in range(FIRST_PAGE + 2)]
    phases[-1]["swarm_lane"] = 2
    late = phases[-1]["id"]
    shared = {"state": "open", "lane": "eng"}
    tasks: list[dict[str, Any]] = [
        {"id": "late", "title": "Late", "phase": late, **shared},
        {"id": "own", "title": "Own", "phase": late, "swarm_lane": 3, **shared},
        {"id": "first", "title": "First", "phase": "p0", **shared},
        {
            "id": "review",
            "title": "Review",
            "phase": "p0",
            "kind": "review",
            "description": "Review the change. Author task own.",
            **shared,
        },
    ]
    return {"phases": phases, "tasks": tasks}


LANES = {"late": 2, "own": 3, "first": 1, "review": 3}


@pytest.mark.feature("swarm-lane-row-pick")
def test_the_open_task_page_answers_the_lane_of_each_task(
    live: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored(monkeypatch, {**document(), **many_phases()})
    status, reply = request(live, "GET", "tasks?state=open")
    assert status == 200
    assert {entry["id"]: entry["marks"]["lane"] for entry in reply["data"]} == LANES
    status, reply = request(live, "GET", "phases?state=open")
    assert status == 200
    assert all(entry["marks"].keys() == {"held"} for entry in reply["data"])


@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_a_row_shows_the_lane_of_a_phase_the_page_has_not_loaded_and_follows_its_move(
    browser: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = ledger_state({"title": "Lanes", **many_phases()}, rev=9)
    monkeypatch.setattr(routes.task_list, "rows", lambda *_: (1, {}, state["tasks"]))
    monkeypatch.setattr(routes, "collection", lambda _services, _slug, name: state.get(name, []))
    services = cast(Any, SimpleNamespace(repository=None, ledger=SimpleNamespace(section=lambda *_: {"held": []})))
    context = browser.new_context(viewport={"width": 1920, "height": 1080})

    def answer(route: Any) -> None:
        parts = urlsplit(route.request.url)
        if route.request.url == PAGE_URL:
            return route.fulfill(body=shell_html(), content_type="text/html")
        if parts.path.endswith("/events"):
            return route.fulfill(body=open_body(state), content_type="text/event-stream")
        if "/sections/" in parts.path:
            return route.fulfill(json=section_reply(state, parts.path.rsplit("/", 1)[1]))
        query = parse_qs(parts.query)
        if query.get("state") == ["open"]:
            window = {name: int(query[name][0]) for name in ("offset", "limit")}
            return route.fulfill(json=routes.open_read(services, "s", parts.path.rsplit("/", 1)[1], window))
        return route.abort()

    context.route("**/*", answer)
    serve_modules(context)
    tab = context.new_page()
    tab.goto(PAGE_URL)
    loaded(tab)
    tab.click("#tasks-box > summary")
    tab.locator("#item-tasks-late").wait_for()
    late = state["phases"][-1]
    assert tab.locator(f"#item-phases-{late['id']}").count() == 0
    assert {name: int(value) for name, (value, _) in picks(tab).items()} == LANES

    def move(lane: int, rev: int) -> None:
        late["swarm_lane"] = lane
        tab.evaluate(
            """async change => {
                const main = document.querySelector('script[type=module]').src;
                (await import(new URL('seed.js', main))).receiveChange(change);
            }""",
            {
                "from": rev - 1,
                "rev": rev,
                "patch": {"o": {"phases": {"u": [late]}, "_meta": {}}},
                "rows": {"phases": {"u": [late["id"]], "gone": []}},
            },
        )
        tab.wait_for_function(f"document.querySelector('#item-tasks-late .lane-pick').value === '{lane}'")
        assert {name: int(value) for name, (value, _) in picks(tab).items()} == {**LANES, "late": lane}

    state["_meta"]["rev"] = 11
    with tab.expect_response(lambda reply: "/sections/meta" in reply.url):
        move(3, 10)
    move(1, 11)
    context.close()


@pytest.fixture
def seated(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = StoreDouble()
    for name, seat in ((SLAVE, "slave@demo"), (OTHER_SLAVE, "slave-2@demo")):
        SeatRegistry(redis).occupy(seat, name, 1)
    monkeypatch.setattr(swarm_store, "redis_client", lambda *_: redis)


@pytest.mark.usefixtures("seated")
@pytest.mark.parametrize("item", ["tasks/t1", "phases/p1"])
@pytest.mark.feature("swarm-lane-property")
def test_the_slave_of_the_front_door_moves_work_and_no_other_slave(item: str) -> None:
    state, rejected = lane_set(item, 2, OTHER_SLAVE)
    assert rejected
    noun = "task" if item.startswith("tasks") else "phase"
    assert f"{OTHER_SLAVE} cannot set a {noun} swarm lane: {PROPOSE}" in state["_meta"]["warnings"]
    state, rejected = lane_set(item, 2, SLAVE)
    assert (rejected, row(state, item)["swarm_lane"]) == ([], 2)
    assert events(state, item) == [(SLAVE, "2")]


@pytest.mark.usefixtures("seated")
@pytest.mark.feature("swarm-lane-property")
def test_the_slave_of_the_front_door_sets_a_lane_on_every_route() -> None:
    routed: tuple[tuple[str, dict[str, Any]], ...] = (
        ("task_update", {"item": "tasks/t1", "fields": {"swarm_lane": 3}}),
        ("phase_update", {"item": "phases/p1", "fields": {"swarm_lane": 2}}),
        ("phase_add", {"phase": "p8", "title": "Added later", "swarm_lane": 2}),
        ("task_add", {"task": "t2", "title": "Work t2", "lane": "eng", "swarm_lane": 2}),
    )
    for kind, fields in routed:
        assert write(kind, by=OTHER_SLAVE, **fields)[1], kind
        assert write(kind, by=SLAVE, **fields)[1] == [], kind
