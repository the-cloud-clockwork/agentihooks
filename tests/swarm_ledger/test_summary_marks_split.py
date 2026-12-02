"""The summary read carries no freeze marks, so a ledger whose marks outgrow the reply budget keeps its Stats panel."""

from typing import Any
from urllib.parse import urlsplit

import pytest

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import resources
from tests.swarm_ledger.ledger_page import (
    PAGE_URL,
    chromium,
    is_events,
    open_body,
    serve_modules,
    served,
    served_ledger,
    shell_html,
    summary_of,
    view_page,
)
from tests.swarm_ledger.test_api_v1 import authority_live, live, request, stored
from tests.swarm_ledger.test_ledger_authority import SLUG
from tests.swarm_ledger.test_summary_read import document

__all__ = ["authority_live", "live"]

LIVE = "t-summary-marks-stay-out-of-the-summary-"
FROZEN_ROW = """(id) => {
  const box = (document.getElementById("tasks") || document.body).closest("details");
  if (box && !box.open) box.open = true;
  const row = document.getElementById(id);
  return !!row && row.classList.contains("frozen");
}"""
STATS_SHOWN = """() => {
  const dd = document.querySelector('[data-stat="started"] dd');
  return !!dd && !["", "—"].includes(dd.textContent.trim());
}"""


def marked_document() -> dict[str, Any]:
    """A ledger whose frozen marks and chat each take more than half the reply budget, so a summary holding both
    exceeds the reply limit while either part fits on its own."""
    state = document()
    state["freezes"] = [
        {"id": "fz-lane", "verb": "freeze", "target": "lane:eng", "by": "operator", "at": 1, "reason": ""}
    ]
    state["tasks"] += [
        {"id": f"{LIVE}{n:04d}", "title": "Live", "state": "open", "lane": "eng", "phase": "p1"} for n in range(3000)
    ]
    state["chat"] = [{"id": f"m-{n}", "by": "eng", "at": n, "text": "Status line " * 85} for n in range(130)]
    return state


def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    stored(monkeypatch, marked_document())
    monkeypatch.setattr(ledger_server, "SUMMARIES", {})
    monkeypatch.setattr(ledger_server, "SECTIONS", {})


@pytest.mark.feature("ledger-page-reply-size")
def test_a_summary_whose_marks_would_pass_the_reply_limit_answers_without_them(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh(monkeypatch)
    status, reply = request(live, "GET", "summary")
    assert status == 200, reply
    assert "marks" not in reply["data"]
    found: dict[str, set[str]] = {"frozen": set(), "held": set()}
    offset: int | None = 0
    total = 0
    while offset is not None:
        status, marks = request(live, "GET", f"sections/marks?offset={offset}&limit=100")
        assert status == 200, marks
        assert resources.reply_size(marks) <= resources.MAX_REPLY
        for key in found:
            found[key].update(marks["data"][key])
        next_offset = marks["next_offset"]
        assert next_offset is None or next_offset > offset
        offset = next_offset
        total = marks["total"]
    assert sum(len(nodes) for nodes in found.values()) == total
    assert f"{LIVE}0000" in {node.partition("/")[2] for node in found["frozen"]}
    holding = {**reply["data"], "marks": {key: sorted(nodes) for key, nodes in found.items()}}
    assert resources.reply_size({"data": holding, "revision": resources.revision(holding)}) > resources.MAX_REPLY


@pytest.mark.feature("ledger-page-reply-size")
def test_the_page_shows_stats_and_freeze_badges_when_marks_outgrow_the_summary(
    live: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh(monkeypatch)
    statuses: dict[str, int] = {}

    def note(answer: Any) -> None:
        path = urlsplit(answer.url).path
        if path.startswith(f"/api/v1/ledgers/{SLUG}/"):
            statuses.setdefault(path.rsplit("/", 1)[1], answer.status)

    with served(ledger_server) as base, chromium() as browser:
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        context.add_cookies([{"name": f"ledger-session-{SLUG}", "value": f"page:{live['admin']}", "url": base}])
        try:
            page = context.new_page()
            page.on("response", note)
            page.goto(f"{base}/{SLUG}", wait_until="commit")
            try:
                page.wait_for_function(FROZEN_ROW, arg=f"item-tasks-{LIVE}0000", timeout=20000)
                page.wait_for_function(STATS_SHOWN, timeout=10000)
            except Exception as exc:
                raise AssertionError(f"no frozen task row or Stats shown; reads answered {statuses}") from exc
            started = page.locator('[data-stat="started"] dd').inner_text()
            phases = page.locator('[data-stat="phases"] dd').inner_text()
            tasks = page.locator('[data-stat="tasks"] dd').inner_text()
        finally:
            context.close()
    assert statuses["summary"] == 200
    assert "marks" not in statuses
    assert started not in ("", "—")
    assert phases.startswith("1 / 2"), phases
    assert tasks.startswith("1 / ") and tasks != "1 / 0", tasks


@pytest.mark.feature("ledger-page-reply-size")
def test_a_refused_marks_read_keeps_the_freeze_badges_the_page_holds() -> None:
    doc = document()
    doc["marks"] = {"frozen": ["tasks/t-open"], "held": []}
    served_state = {"rev": doc["_meta"]["rev"], "marks": 200}
    reads = {"summary": 0, "marks": 0}

    def answer(route: Any) -> None:
        path = urlsplit(route.request.url).path
        view = served_ledger({**doc, "_meta": {**doc["_meta"], "rev": served_state["rev"]}})
        if path.endswith("/events"):
            return route.fulfill(body=open_body(view), content_type="text/event-stream")
        if path.endswith("/summary"):
            reads["summary"] += 1
            return route.fulfill(json={"data": summary_of(view), "revision": "r"})
        if path.endswith("/sections/marks"):
            reads["marks"] += 1
            if served_state["marks"] != 200:
                return route.fulfill(status=served_state["marks"], body="refused")
            return route.fulfill(json={"data": view["marks"], "revision": "r"})
        return route.fulfill(json=view_page(view, path.rsplit("/", 1)[1]))

    with chromium() as browser:
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        try:
            page.route(PAGE_URL, lambda route: route.fulfill(body=shell_html(), content_type="text/html"))
            serve_modules(page)
            page.route(lambda url: is_events(url), answer)
            page.goto(PAGE_URL)
            page.wait_for_function(FROZEN_ROW, arg="item-tasks-t-open", timeout=20000)
            page.wait_for_function(STATS_SHOWN, timeout=10000)
            seeded = dict(reads)
            served_state.update(rev=served_state["rev"] + 1, marks=500)
            for _ in range(80):
                if reads["summary"] > seeded["summary"]:
                    break
                page.wait_for_timeout(250)
            page.wait_for_timeout(500)
            still = page.evaluate(FROZEN_ROW, "item-tasks-t-open")
            started = page.locator('[data-stat="started"] dd').inner_text()
        finally:
            page.close()
    assert reads["summary"] > seeded["summary"], reads
    assert reads["marks"] == seeded["marks"] == 0
    assert still
    assert started not in ("", "—")
