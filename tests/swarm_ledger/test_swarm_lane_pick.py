from types import SimpleNamespace
from typing import Any

import pytest

from tests.swarm_ledger.test_freeze_page import browser, page, phase, sent_ops, task
from tests.swarm_ledger.test_page_live_rows import apply, opened
from tests.swarm_ledger.test_rendered_from_api import apply_ops

__all__ = ["browser", "page"]

DOC: dict[str, Any] = {
    "phases": [{**phase("p1", "plans/hier", "Plan hierarchy"), "swarm_lane": 2}, phase("p2", "plans/v2", "Tier 1")],
    "tasks": [
        task("t1", "p1"),
        {**task("t2", "p1"), "swarm_lane": 3},
        task("t3", "p2"),
        {**task("t4", "p1"), "state": "done", "done": True},
        {**task("t5", "p1"), "swarm_lane": 1},
    ],
}
lanes = pytest.mark.parametrize("page", [{"freezes": [], "doc": DOC}], indirect=True)


def picks(tab: Any, kind: str = "lane") -> dict[str, tuple[str, bool]]:
    found = tab.eval_on_selector_all(
        f"#tasks .{kind}-pick", "(all) => all.map((el) => [el.closest('li').id, el.value, el.disabled])"
    )
    return {row.removeprefix("item-tasks-"): (value, off) for row, value, off in found}


@lanes
@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_each_task_row_shows_its_own_lane_else_its_phases_else_1(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert picks(tab) == {
        "t1": ("2", False),
        "t2": ("3", False),
        "t3": ("1", False),
        "t4": ("2", True),
        "t5": ("1", False),
    }
    pick = tab.locator("#item-tasks-t1 .rank-pick + .lane-pick")
    assert pick.locator("option").all_text_contents() == ["lane 1", "lane 2", "lane 3"]
    assert pick.get_attribute("aria-label") == "Swarm lane of Task t1"


@lanes
@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_no_other_part_of_the_page_shows_a_lane(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert tab.locator("#phases > li, #phases .plan-phases > li").count() >= len(DOC["phases"])
    assert tab.locator(".lane-pick").count() == tab.locator("#tasks .lane-pick").count() == len(DOC["tasks"])
    assert "lane" not in tab.locator("#phases").inner_text().lower()


@lanes
@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_a_changed_pick_sends_the_lane_of_the_task(page: tuple[Any, dict[str, Any]]) -> None:
    tab, sent = page
    tab.select_option('[data-focus="lane:tasks/t1"]', "3")
    assert sent_ops(tab, sent, "swarm_lane_set") == [{"op": "swarm_lane_set", "item": "tasks/t1", "lane": 3}]


@pytest.mark.parametrize(("kind", "stored", "chosen"), [("lane", "2", "3"), ("rank", "normal", "high")])
@lanes
@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_a_pick_waits_for_the_server_and_a_refusal_puts_the_stored_value_back(
    page: tuple[Any, dict[str, Any]], kind: str, stored: str, chosen: str
) -> None:
    tab, _ = page
    held: list[Any] = []
    tab.route("**/saves", lambda route: held.append(route) if route.request.method == "PUT" else route.fallback())
    before = {name: picks(tab, name)["t1"] for name in ("lane", "rank")}
    assert before[kind] == (stored, False)
    with tab.expect_request(lambda request: request.method == "PUT"):
        tab.select_option(f'[data-focus="{kind}:tasks/t1"]', chosen)
    sending = {name: (value, True) for name, (value, _) in before.items()}
    assert {name: picks(tab, name)["t1"] for name in before} == {**sending, kind: (chosen, True)}
    refused = [op["id"] for op in held[0].request.post_data_json["ops"]]
    held[0].fulfill(json={"applied": [], "rejected": refused, "_meta": {"rev": 1, "warnings": ["refused"]}})
    tab.locator(f"#item-tasks-t1 .{kind}-pick:enabled").wait_for()
    assert {name: picks(tab, name)["t1"] for name in before} == before


@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_a_phase_that_moves_redraws_only_the_tasks_that_take_its_lane(browser: Any) -> None:
    tab = opened(browser, {"title": "Lanes", **DOC})
    redrawn = apply(tab, {"list": "phases", "id": "p1", "set": {"swarm_lane": 3}})
    assert redrawn == ["item-phases-p1", "item-tasks-t1", "item-tasks-t4"]
    assert {name: value for name, (value, _) in picks(tab).items()} == {
        "t1": "3",
        "t2": "3",
        "t3": "1",
        "t4": "3",
        "t5": "1",
    }
    tab.close()


@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.browser
def test_both_picks_show_a_focus_ring_and_fit_a_finger(browser: Any) -> None:
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    tab = opened(SimpleNamespace(new_page=lambda **_: context.new_page()), {"title": "Lanes", **DOC})
    tab.focus("#item-tasks-t1 .task-id")
    for kind in ("rank", "lane"):
        tab.keyboard.press("Tab")
        shown = tab.evaluate(
            "() => { const el = document.activeElement, css = getComputedStyle(el);"
            " return [el.className.split(' ')[0], css.outlineStyle, css.outlineWidth, el.offsetHeight >= 32]; }"
        )
        assert shown == [f"{kind}-pick", "solid", "2px", True]
    context.close()


@pytest.mark.feature("swarm-lane-row-pick")
def test_a_lane_set_is_pending_until_the_server_answers_and_no_lane_is_made_up() -> None:
    sent = {"op": "swarm_lane_set", "id": "l1", "item": "tasks/t1", "lane": 3}
    state = apply_ops(DOC, [sent])
    assert state["pending"] == {"tasks/t1": sent}
    assert [row.get("swarm_lane") for row in state["tasks"]] == [None, 3, None, None, 1]
    assert [row.get("swarm_lane") for row in state["phases"]] == [2, None]
