"""The metrics column shows the three swarm lanes after In PR, with a swarm and without one."""

from typing import Any

import pytest

from tests.swarm_ledger.ledger_page import chromium, ledger_state, shell_html, show

INTENT = "Ship the page of the lanes"
DOC: dict[str, Any] = {
    "title": "Lanes",
    "overview": "o",
    "phases": [{"id": "p3", "title": "Third", "description": "d", "swarm_lane": 3}],
    "tasks": [
        {"id": "plain", "title": "Plain", "state": "open"},
        {"id": "second", "title": "Second", "state": "claimed", "swarm_lane": 2},
        {"id": "third", "title": "Third", "state": "open", "phase": "p3"},
        {"id": "own", "title": "Own", "state": "blocked", "swarm_lane": 2, "phase": "p3"},
        {"id": "gone", "title": "Gone", "state": "done", "done": True, "swarm_lane": 2},
        {"id": "outside", "title": "Outside", "state": "open", "swarm_lane": 3, "out_of_scope": True},
    ],
}
SWARM: dict[str, Any] = {"config": {"state": "running", "max_eng": 3, "max_ci": 1}, "agents": [], "tasks": {}}
LANES = {
    "1": {"tasks": 1408, "agents": 15, "share": 18, "intent": ""},
    "2": {"tasks": 14, "agents": 5, "share": 6, "intent": INTENT},
    "3": {"tasks": 1, "agents": 0, "share": 0, "intent": ""},
}
COUNTED = [["Lane 1", "1 task", None], ["Lane 2", "2 tasks", None], ["Lane 3", "1 task", None]]
READ = """rows => rows.map(r => [r.querySelector("dt").textContent, r.querySelector("dd").textContent,
  r.getAttribute("title"), r.dataset.stat, r.querySelectorAll("dt .stat-grip").length,
  r.querySelector("dd").scrollWidth <= r.querySelector("dd").clientWidth])"""


@pytest.fixture(scope="module")
def browser() -> Any:
    with chromium() as launched:
        yield launched


def column(browser: Any, swarm: dict[str, Any] | None) -> list[list[Any]]:
    tab = browser.new_page(viewport={"width": 1920, "height": 1080})
    try:
        show(tab, shell_html(), ledger=ledger_state(DOC), swarm=swarm)
        if swarm is not None:
            tab.wait_for_function("() => document.querySelector('#stats [data-stat=\"open\"] dd').textContent !== '—'")
        return tab.eval_on_selector_all("#stats > .stat", READ)
    finally:
        tab.close()


@pytest.mark.browser
@pytest.mark.feature("swarm-lane-metrics")
def test_each_lane_shows_its_tasks_and_its_agents_against_its_share_after_in_pr(browser: Any) -> None:
    rows = column(browser, {**SWARM, "swarm_lanes": LANES})
    at = [row[0] for row in rows].index("In PR")
    assert [row[:3] for row in rows[at : at + 5]] == [
        ["In PR", "0", None],
        ["Lane 1", "1408 tasks · 15 of 18 agents", None],
        ["Lane 2", "14 tasks · 5 of 6 agents", INTENT],
        ["Lane 3", "1 task · 0 of 0 agents", None],
        ["Done today", "0", None],
    ]
    assert [row[3:] for row in rows[at + 1 : at + 4]] == [[f"lane-{lane}", 1, True] for lane in (1, 2, 3)]


@pytest.mark.browser
@pytest.mark.parametrize("swarm", [None, SWARM], ids=["no swarm", "a status from before the lanes"])
@pytest.mark.feature("swarm-lane-metrics")
def test_without_lane_figures_the_rows_count_the_tasks_of_the_document(
    browser: Any, swarm: dict[str, Any] | None
) -> None:
    rows = column(browser, swarm)
    at = [row[0] for row in rows].index("In PR")
    assert [row[:3] for row in rows[at + 1 : at + 4]] == COUNTED


@pytest.mark.browser
@pytest.mark.feature("swarm-lane-metrics")
def test_a_lane_row_moves_by_its_grip(browser: Any) -> None:
    tab = browser.new_page(viewport={"width": 1920, "height": 1080})
    show(tab, shell_html(), ledger=ledger_state(DOC))
    tab.locator('#stats [data-stat="lane-2"] .stat-grip').focus()
    tab.keyboard.press("ArrowUp")
    keys = tab.eval_on_selector_all("#stats > .stat", "rows => rows.map(r => r.dataset.stat)")
    assert keys[keys.index("lane-2") : keys.index("lane-3") + 1] == ["lane-2", "lane-1", "lane-3"]
    tab.close()
