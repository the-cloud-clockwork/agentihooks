import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from scripts.swarm_ledger.api import resources
from tests.swarm_ledger.ledger_page import (
    PAGE_URL,
    ledger_state,
    loaded,
    open_body,
    section_reply,
    serve_modules,
    shell_html,
)
from tests.swarm_ledger.test_freeze_page import browser

__all__ = ["browser"]


@pytest.mark.feature("ledger-page-row-marks")
@pytest.mark.parametrize(("field", "before", "after"), [("enhances", "t00001", "t00002"), ("rank", "normal", "urgent")])
@pytest.mark.browser
def test_row_marks_survive_real_open_paging_and_a_freeze_refresh(
    browser: Any, field: str, before: str, after: str
) -> None:
    state = ledger_state(
        {
            "title": "Page row marks",
            "tasks": [
                {
                    "id": f"t{n:05}",
                    "title": f"Task {n}",
                    "state": "open",
                    "lane": "eng",
                    "marks": {"frozen": n % 2 == 0, "held": n % 2 == 1},
                }
                for n in range(40)
            ],
        },
        rev=9,
    )
    changed = state["tasks"][21]
    changed[field] = before
    if field == "enhances":
        changed["lane"] = "plan"
    state["tasks"][2]["marks"] = {"frozen": False, "held": False}
    reads = []
    context = browser.new_context(viewport={"width": 1920, "height": 1080})

    def answer(route: Any) -> None:
        parts = urlsplit(route.request.url)
        if route.request.url == PAGE_URL:
            return route.fulfill(body=shell_html(), content_type="text/html")
        if parts.path.endswith("/events"):
            opened = {**state, "_meta": {**state["_meta"], "rev": 9}}
            return route.fulfill(body=open_body(opened), content_type="text/event-stream")
        if "/sections/marks" in parts.path:
            reads.append(parts.path)
            return route.fulfill(status=503, json={"error": "No bulk marks read"})
        if "/sections/" in parts.path:
            return route.fulfill(json=section_reply(state, parts.path.rsplit("/", 1)[1]))
        query = parse_qs(parts.query)
        if query.get("state") == ["open"]:
            name = parts.path.rsplit("/", 1)[1]
            page = resources.open_page(
                list(enumerate(state.get(name, []))),
                {"offset": int(query["offset"][0]), "limit": int(query["limit"][0])},
            )
            return route.fulfill(json=page)
        return route.abort()

    context.route("**/*", answer)
    serve_modules(context)
    tab = context.new_page()

    def deliver(parts: dict[str, Any], rows: dict[str, Any]) -> None:
        previous = state["_meta"]["rev"]
        state["_meta"]["rev"] += 1
        tab.evaluate(
            """async change => {
                const main = document.querySelector('script[type=module]').src;
                const seed = await import(new URL('seed.js', main));
                seed.receiveChange(change);
            }""",
            {"from": previous, "rev": state["_meta"]["rev"], "patch": {"o": parts}, "rows": rows},
        )

    tab.goto(PAGE_URL)
    loaded(tab)
    tab.click("#tasks-box > summary")
    expect(tab.locator("#item-tasks-t00000")).to_have_class(re.compile(r"\bfrozen\b"))
    expect(tab.locator("#item-tasks-t00001")).to_have_class(re.compile(r"\bheld\b"))
    tab.locator('button[data-open="tasks"]').click()
    expect(tab.locator("#item-tasks-t00020")).to_have_class(re.compile(r"\bfrozen\b"))
    expect(tab.locator("#item-tasks-t00021")).to_have_class(re.compile(r"\bheld\b"))
    for value, is_held in ((after, False), (before, True)):
        changed[field] = value
        changed["marks"] = {"frozen": False, "held": is_held}
        raw = {key: value for key, value in changed.items() if key != "marks"}
        deliver({"tasks": {"u": [raw]}}, {"tasks": {"u": [changed["id"]], "gone": []}})
        row = tab.locator("#item-tasks-t00021")
        if is_held:
            expect(row).to_have_class(re.compile(r"\bheld\b"))
        else:
            expect(row).not_to_have_class(re.compile(r"\bheld\b"))
    for row in state["tasks"]:
        row["marks"] = {"frozen": False, "held": False}
    deliver({"freezes": {"v": []}}, {})
    expect(tab.locator("#item-tasks-t00020")).not_to_have_class(re.compile(r"\bfrozen\b"))
    expect(tab.locator("#item-tasks-t00021")).not_to_have_class(re.compile(r"\bheld\b"))
    assert reads == []
    context.close()
