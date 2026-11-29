import json
from typing import Any

import pytest

from tests.swarm_ledger.ledger_page import PAGE_URL
from tests.swarm_ledger.test_page_section_loads import DOC, browser, ledger_change, section_page

__all__ = ["browser", "section_page"]


@pytest.mark.feature("ledger-section-meta-isolation")
@pytest.mark.parametrize("late", ["meta", "counts"])
def test_page_counts_and_header_survive_either_response_order(
    section_page: tuple[Any, dict[str, Any]], late: str
) -> None:
    page, state = section_page
    state["view"]["tasks"] = [{"id": f"t-{n}", "title": f"Task {n}", "state": "open"} for n in range(25)]
    state["view"]["_meta"]["closed"] = {"tasks": {"hidden": 5, "kept": 10, "ids": []}}
    page.add_init_script(
        """(late => {
      const original = window.fetch;
      window.fetch = (url, options) => String(url).includes('/sections/' + late)
        ? new Promise(resolve => { window.releasePart = () => resolve(original(url, options)); })
        : original(url, options);
    })("""
        + json.dumps(late)
        + ");"
    )
    page.goto(PAGE_URL)
    page.wait_for_function("() => typeof window.releasePart === 'function'", timeout=15000)
    if late == "meta":
        page.wait_for_function(
            """async () => {
          const main = document.querySelector('script[type=module]').src;
          const seed = await import(new URL('seed.js', main));
          const sync = await import(new URL('sync.js', main));
          return seed.openLeft('tasks') === 5 && sync.closedLeft('tasks') === 5;
        }""",
            timeout=15000,
        )
    else:
        page.wait_for_function(
            "title => document.querySelector('#title').textContent === title", arg=DOC["title"], timeout=15000
        )
    page.evaluate("window.releasePart()")
    page.wait_for_function(
        """async title => {
      const main = document.querySelector('script[type=module]').src;
      const seed = await import(new URL('seed.js', main));
      const sync = await import(new URL('sync.js', main));
      return seed.openLeft('tasks') === 5 && sync.closedLeft('tasks') === 5
        && document.querySelector('#title').textContent === title;
    }""",
        arg=DOC["title"],
        timeout=15000,
    )
    assert state["calls"]["sections/counts"] == 1
    assert page.locator("#overview").text_content() == DOC["overview"]
    state["view"]["_meta"]["closed"]["tasks"]["hidden"] = 8
    revision = page.evaluate(
        """async () => {
      const main = document.querySelector('script[type=module]').src;
      return (await import(new URL('sync.js', main))).meta.rev;
    }"""
    )
    ledger_change(
        page, {"from": revision, "rev": revision + 1, "patch": {"o": {}}, "rows": {"tasks": {"u": [], "gone": []}}}
    )
    page.wait_for_function(
        """async () => {
      const main = document.querySelector('script[type=module]').src;
      return (await import(new URL('sync.js', main))).closedLeft('tasks') === 8;
    }""",
        timeout=15000,
    )
    assert state["calls"]["sections/counts"] == 2


@pytest.mark.feature("ledger-section-meta-isolation")
def test_failed_counts_leave_the_header_and_sections_readable(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    state["failed"].add("sections/counts")
    page.goto(PAGE_URL)
    page.wait_for_function(
        "title => document.querySelector('#title').textContent === title", arg=DOC["title"], timeout=15000
    )
    page.wait_for_selector('[data-read-error="counts"]', state="attached", timeout=15000)
    assert page.locator("#overview").text_content() == DOC["overview"]
    assert "Task readable" in page.locator("#tasks").text_content()
    assert page.locator('[data-read-error="meta"]').count() == 0
