import copy
from collections.abc import Iterator
from typing import Any

import pytest

from tests.swarm_ledger.ledger_page import fulfill_events, is_events, ledger_state, loaded, serve_modules, shell_html
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser
URL = "http://ledger.test/focus-page"
AT = 1791600000000
SWARM = {"config": {"slug": "s", "state": "running", "max_eng": 1, "max_ci": 1}, "agents": [], "tasks": {}}


def phase(pid: str, plan: str, title: str) -> dict[str, Any]:
    return {"id": pid, "title": title, "description": "", "done": False, "depends_on": [], "plan": plan}


def task(tid: str, phase_id: str, lane: str = "eng", slice_id: str = "") -> dict[str, Any]:
    return {"id": tid, "title": f"Task {tid}", "phase": phase_id, "lane": lane, "state": "open", "slice": slice_id}


def focus(target: str) -> dict[str, Any]:
    return {"id": f"f-{target}", "verb": "focus", "target": target, "by": "operator", "at": AT, "reason": ""}


DOC: dict[str, Any] = {
    "title": "Focus",
    "overview": "",
    "plans": [{"id": "hier", "title": "Plan hierarchy"}, {"id": "v2", "title": "Swarm v2"}],
    "phases": [
        phase("p1", "plans/hier", "Plan hierarchy"),
        phase("p2", "plans/v2", "Tier 1"),
        phase("p3", "plans/v2", "Tier 2"),
        {**phase("p4", "plans/v2", "Old tier"), "out_of_scope": True},
    ],
    "slices": [{"id": "hier.hy-page", "phase": "phases/p1", "anchor": "hy-page", "lines": "1-4"}],
    "tasks": [
        task("t1", "p1", slice_id="slices/hier.hy-page"),
        task("t2", "p2"),
        task("t3", "p1", lane="ci"),
        {**task("t5", "p3"), "merged_into": "t1"},
    ],
}


@pytest.fixture
def page(browser: Any, request: pytest.FixtureRequest) -> Iterator[tuple[Any, dict[str, Any]]]:
    param: Any = getattr(request, "param", [])
    setup: dict[str, Any] = param if isinstance(param, dict) else {"freezes": param}
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    from scripts.swarm_ledger import ledger_server

    html = shell_html().replace("__LEDGER_PAGE__", ledger_server.served_version())
    sent: dict[str, Any] = {"ops": [], "changes": []}
    freezes: list[dict[str, Any]] = list(setup["freezes"])
    doc: dict[str, Any] = copy.deepcopy({**DOC, **setup.get("doc", {})})
    rev = {"value": 1}

    def answer(route: Any) -> None:
        if route.request.url == URL:
            return route.fulfill(body=html, content_type="text/html")
        if route.request.method == "PUT":
            body = route.request.post_data_json
            sent["ops"].extend(body.get("ops", []))
            sent["changes"].extend(body.get("changes", []))
            for change in body.get("changes", []):
                kind, item, field = change["path"].split("/")
                next(row for row in doc[kind] if row["id"] == item)[field] = change["value"]
            if body.get("ops") or body.get("changes"):
                rev["value"] += 1
            applied = [op["id"] for op in body.get("ops", [])]
            return route.fulfill(
                json={"applied": applied, "rejected": [], "_meta": {"rev": rev["value"], "warnings": []}}
            )
        return route.abort()

    context.route("**/*", answer)
    serve_modules(context)

    def view() -> dict[str, Any]:
        state = ledger_state({**doc, "freezes": freezes}, rev=rev["value"])
        return ledger_server.page_view(state, "", setup.get("watched", False))

    context.route(is_events, lambda route: fulfill_events(route, view(), SWARM))
    # The first server import inside the route handler can outlast the page load timeout on a loaded runner.
    view()
    tab = context.new_page()
    tab.set_default_timeout(3000)
    tab.set_default_navigation_timeout(15000)
    tab.on("dialog", lambda dialog: dialog.accept())
    tab.goto(URL)
    loaded(tab)
    tab.click("#tasks-box > summary")
    tab.locator("#item-tasks-t1").wait_for()
    yield tab, sent
    context.close()


def sent_ops(tab: Any, sent: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    for _ in range(40):
        if any(op["op"] == kind for op in sent["ops"]):
            break
        tab.wait_for_timeout(50)
    return [{k: v for k, v in op.items() if k != "id"} for op in sent["ops"] if op["op"] == kind]


def row_state(tab: Any, selector: str) -> dict[str, Any]:
    return tab.evaluate(
        """(sel) => {
          const li = document.querySelector(sel);
          const off = (q) => [...li.querySelectorAll(`:scope > .row ${q}`)].map((el) => el.disabled);
          return {
            held: li.classList.contains("held"),
            flake: !!li.querySelector(":scope > .snowflake"),
            checkbox: off("input[type=checkbox]"),
            rank: off(".rank-pick"),
            verdicts: off(".approve, .deny"),
            scope: off(".scope"),
          };
        }""",
        selector,
    )


def held_tasks(tab: Any, *ids: str) -> dict[str, bool]:
    return {tid: row_state(tab, f"#item-tasks-{tid}")["held"] for tid in ids}


@pytest.mark.feature("ledger-focus-marks")
@pytest.mark.browser
def test_no_plan_phase_slice_or_task_row_carries_a_freeze_button(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    for selector in ("#item-plans-hier", "#item-phases-p1", "#item-slices-hier\\.hy-page", "#item-tasks-t1"):
        assert tab.locator(selector).count() == 1
    assert tab.locator(".freeze").count() == 0
    assert tab.locator("#item-plans-hier > .plan-head .scope").count() == 1


@pytest.mark.parametrize("page", [[focus("plans/hier")]], indirect=True)
@pytest.mark.feature("ledger-focus-marks")
@pytest.mark.browser
def test_a_held_row_keeps_its_controls_and_comments_open(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    for selector in ("#item-phases-p2", "#item-phases-p3"):
        assert row_state(tab, selector) == {
            "held": True,
            "flake": True,
            "checkbox": [False],
            "rank": [],
            "verdicts": [False, False],
            "scope": [False],
        }
        tab.click(f"{selector} > details[data-key] > summary")
        tab.click(f"{selector} > details[data-key] button.add")
        assert tab.locator(f"{selector} > details[data-key] textarea").first.is_enabled()
    state = row_state(tab, "#item-tasks-t2")
    assert (state["held"], state["flake"], state["rank"], state["verdicts"]) == (True, True, [False], [False, False])


@pytest.mark.parametrize("page", [[focus("plans/hier")]], indirect=True)
@pytest.mark.feature("ledger-focus-marks")
@pytest.mark.browser
def test_a_focus_puts_the_snowflake_on_items_outside_it_only(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    outside = row_state(tab, "#item-phases-p2")
    assert (outside["held"], outside["flake"], outside["checkbox"]) == (True, True, [False])
    assert row_state(tab, "#item-tasks-t2")["held"] is True
    assert tab.locator("#item-plans-v2 > .plan-head > .snowflake").count() == 1
    for selector in ("#item-phases-p1", "#item-tasks-t1", "#item-tasks-t3"):
        state = row_state(tab, selector)
        assert (state["held"], state["flake"]) == (False, False)
    assert tab.locator("#item-plans-hier > .plan-head > .snowflake").count() == 0


@pytest.mark.parametrize("page", [[focus("slices/hier.hy-page")]], indirect=True)
@pytest.mark.browser
def test_a_slice_focus_holds_the_tasks_outside_the_slice(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert held_tasks(tab, "t1", "t2", "t3") == {"t1": False, "t2": True, "t3": True}


@pytest.mark.browser
def test_marking_a_plan_out_of_scope_sends_its_change(page: tuple[Any, dict[str, Any]]) -> None:
    tab, sent = page
    tab.click("#item-plans-v2 > .plan-head .scope")
    for _ in range(40):
        if sent["changes"]:
            break
        tab.wait_for_timeout(50)
    assert sent["changes"] == [{"path": "plans/v2/out_of_scope", "value": True, "base": False}]
    assert tab.evaluate("() => document.querySelector('#item-plans-v2').classList.contains('out')") is True


@pytest.mark.browser
def test_the_snowflake_colour_is_a_palette_token_without_glow(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    style = tab.evaluate(
        """() => {
          const flake = document.createElement('span');
          flake.className = 'snowflake';
          document.body.append(flake);
          const s = getComputedStyle(flake);
          const token = getComputedStyle(document.documentElement).getPropertyValue('--frozen').trim();
          return { token, color: s.color, shadow: s.textShadow, filter: s.filter };
        }"""
    )
    assert style["token"]
    assert (style["shadow"], style["filter"]) == ("none", "none")


@pytest.mark.parametrize("page", [[focus("tasks/t1")]], indirect=True)
@pytest.mark.browser
def test_focusing_a_group_lead_leaves_its_members_unheld(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert held_tasks(tab, "t1", "t5", "t2", "t3") == {"t1": False, "t5": False, "t2": True, "t3": True}


@pytest.mark.parametrize("page", [[focus("lane:ci")]], indirect=True)
@pytest.mark.browser
def test_a_lane_focus_holds_tasks_outside_the_lane_and_no_phase(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert held_tasks(tab, "t1", "t3") == {"t1": True, "t3": False}
    for selector in ("#item-phases-p1", "#item-phases-p2"):
        assert row_state(tab, selector)["held"] is False
    assert tab.locator("#item-plans-v2 > .plan-head > .snowflake").count() == 0


@pytest.mark.parametrize("page", [[focus("phases/p1")]], indirect=True)
@pytest.mark.browser
def test_a_folded_task_without_stored_ancestry_follows_its_merged_target(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert held_tasks(tab, "t5", "t2") == {"t5": False, "t2": True}


MERGE_CYCLE = {
    "tasks": [*DOC["tasks"], {**task("t6", "p2"), "merged_into": "t7"}, {**task("t7", "p3"), "merged_into": "t6"}]
}


@pytest.mark.parametrize("page", [{"freezes": [focus("phases/p3")], "doc": MERGE_CYCLE}], indirect=True)
@pytest.mark.browser
def test_folded_tasks_merged_into_each_other_render_and_share_their_focus(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert held_tasks(tab, "t6", "t7", "t2") == {"t6": False, "t7": False, "t2": True}


BAD_PHASE = {
    "phases": [*DOC["phases"], {**phase("p9", "plans/v2", "Broken"), "depends_on": "p1"}],
    "followups": [{"id": "u1", "text": "Later", "done": False, "comments": []}],
}


@pytest.mark.parametrize("page", [{"freezes": [], "doc": BAD_PHASE}], indirect=True)
@pytest.mark.browser
def test_one_malformed_item_leaves_the_other_sections_rendered(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert tab.locator("#item-tasks-t2").count() == 1
    assert tab.locator("#item-followups-u1").count() == 1


@pytest.mark.parametrize("page", [[]], indirect=True)
@pytest.mark.browser
def test_the_page_marks_its_first_full_render_once(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    marks = tab.evaluate("() => performance.getEntriesByName('ledger-rendered').map((m) => m.entryType)")
    assert marks == ["mark"]
