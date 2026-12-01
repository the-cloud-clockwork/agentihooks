"""The summary read carries no freeze marks, so a ledger whose marks outgrow the reply budget keeps its Stats panel."""

from typing import Any
from urllib.parse import urlsplit

import pytest

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import resources
from tests.swarm_ledger.ledger_page import chromium, served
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


def marked_document() -> dict[str, Any]:
    """A ledger whose frozen marks and chat each take more than half the reply budget, so a summary holding both
    passes the reply limit while either part fits on its own."""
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
    live: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh(monkeypatch)
    status, reply = request(live, "GET", "summary")
    assert status == 200, reply
    assert "marks" not in reply["data"]
    status, marks = request(live, "GET", "sections/marks")
    assert status == 200, marks
    assert f"{LIVE}0000" in {node.partition("/")[2] for node in marks["data"]["frozen"]}
    assert resources.reply_size(reply) + resources.reply_size(marks) > resources.MAX_REPLY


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
            except Exception as exc:
                raise AssertionError(f"no frozen task row shown; reads answered {statuses}") from exc
            started = page.locator('[data-stat="started"] dd').inner_text()
            tasks = page.locator('[data-stat="tasks"] dd').inner_text()
        finally:
            context.close()
    assert statuses["summary"] == 200
    assert statuses["marks"] == 200
    assert started not in ("", "—")
    assert tasks != "0 / 0", tasks
