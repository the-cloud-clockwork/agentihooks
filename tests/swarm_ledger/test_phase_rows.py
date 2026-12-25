import json
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger.ledger_page import (
    ledger_state,
    loaded,
    serve_modules,
    shell_html,
)
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser
ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests" / "fixtures" / "phase_lifecycle.json").read_text())
URL = "http://ledger.test/phase-rows"
DOC = {
    "title": "Phase rows",
    "overview": "o",
    "phases": [
        {"id": "p1", "title": "Inbox", "description": "first"},
        {"id": "p2", "title": "Seats", "description": "second", "planning": "auto"},
        {"id": "p3", "title": "Release", "description": "third", "depends_on": ["p1", "p2"]},
    ],
    "tasks": [{"id": "plan-p2", "title": "Plan seats", "phase": "p2", "kind": "plan", "lane": "plan", "state": "open"}],
}


def served_answers():
    from scripts.swarm_ledger import ledger_server

    answers = []
    for c in CASES:
        view = ledger_server.page_view(
            {"phases": c["phases"], "tasks": c["tasks"], "_meta": {}}, *ledger_server.NO_DOCTOR
        )
        status = view["phase_status"]
        answers.append([status[c["phase"]]["state"], status[c["phase"]]["label"]])
    return answers


def test_the_served_status_carries_the_same_lifecycle_and_label_as_the_fixture():
    assert served_answers() == [[c["state"], c["label"]] for c in CASES]


@pytest.fixture
def context(browser):
    context = browser.new_context(viewport={"width": 1600, "height": 900})
    html = shell_html()
    context.route(
        "**/*",
        lambda route: route.fulfill(body=html, content_type="text/html") if route.request.url == URL else route.abort(),
    )
    serve_modules(context, ledger_state(DOC))
    yield context
    context.close()


def rows(page):
    page.wait_for_selector("#phases > li .phase-state", state="attached")
    return page.evaluate(
        """() => [...document.querySelectorAll("#phases > li")].map((li) => [
          li.querySelector(".phase-state").textContent, li.querySelector(".phase-body .desc").textContent])"""
    )


@pytest.mark.browser
def test_each_phase_row_shows_its_lifecycle_and_a_waiting_phase_names_its_blockers(context):
    page = context.new_page()
    page.goto(URL)
    loaded(page)
    assert rows(page) == [["Building", "first"], ["Building", "second"], ["Waits for phase Inbox, Seats", "third"]]


@pytest.mark.feature("ledger-control-says-state-once")
@pytest.mark.browser
def test_a_phase_row_never_repeats_its_box_or_its_scope_toggle_in_words(browser: Any) -> None:
    phases = [
        {"id": "p1", "title": "Inbox", "description": "first", "done": True},
        {"id": "p2", "title": "Seats", "description": "second", "out_of_scope": True},
        {"id": "p3", "title": "Release", "description": "third", "done": True, "out_of_scope": True},
        {"id": "p4", "title": "Notes", "description": "fourth"},
    ]
    context = browser.new_context(viewport={"width": 1600, "height": 900})
    html = shell_html()
    context.route(
        "**/*",
        lambda route: route.fulfill(body=html, content_type="text/html") if route.request.url == URL else route.abort(),
    )
    serve_modules(context, ledger_state({**DOC, "phases": phases, "tasks": []}))
    page = context.new_page()
    page.goto(URL)
    loaded(page)
    page.locator("#item-phases-p4 .phase-state").wait_for(state="attached")
    assert page.locator("#item-phases-p1 input[type=checkbox]").is_checked()
    assert page.locator("#item-phases-p1 .phase-state").count() == 0
    assert page.locator("#item-phases-p2 .scope").get_attribute("aria-pressed") == "true"
    assert page.locator("#item-phases-p2 .phase-state").count() == 0
    assert page.locator("#item-phases-p3 .scope").count() == 0
    assert page.locator("#item-phases-p3 .phase-state").text_content() == "Out of scope"
    assert page.locator("#item-phases-p4 .phase-state").text_content() == "Building"
    page.locator("#item-phases-p4 input[type=checkbox]").check()
    page.locator("#item-phases-p4.done").wait_for(state="attached")
    assert page.locator("#item-phases-p4 .phase-state").count() == 0
    page.locator("#item-phases-p1 input[type=checkbox]").uncheck()
    page.locator("#item-phases-p1:not(.done)").wait_for(state="attached")
    assert page.locator("#item-phases-p1 .phase-state").count() == 0
    context.close()


@pytest.mark.browser
def test_a_phase_row_never_folds_and_always_shows_its_description(context):
    page = context.new_page()
    page.goto(URL)
    loaded(page)
    assert page.locator("#phases details:not([data-key])").count() == 0
    assert page.locator("#item-phases-p3 .phase-body .desc").is_visible()


@pytest.mark.browser
def test_a_phase_stored_with_a_plan_review_builds_and_offers_no_review_button(browser) -> None:
    reviewed = {**DOC["phases"][0], "planning": "auto", "review": {"state": "pending"}}
    context = browser.new_context(viewport={"width": 1600, "height": 900})
    html = shell_html()
    context.route(
        "**/*",
        lambda route: route.fulfill(body=html, content_type="text/html") if route.request.url == URL else route.abort(),
    )
    serve_modules(context, ledger_state({**DOC, "phases": [reviewed, *DOC["phases"][1:]]}))
    page = context.new_page()
    page.goto(URL)
    loaded(page)
    assert page.locator("#item-phases-p1 .phase-state").text_content() == "Building"
    assert page.locator(".phase-body button").count() == 0
    context.close()
