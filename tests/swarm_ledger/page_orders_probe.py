import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger.test_page_events import browser as browser
from tests.swarm_ledger.test_page_events import live as live
from tests.swarm_ledger.test_page_events import (
    test_tabs_get_ledger_and_swarm_changes_without_polling_the_document as exercise_tabs,
)


@pytest.mark.feature("ledger-orders-panel")
@pytest.mark.parametrize("attempt", range(30))
def test_capture_tab_order_reads(browser: Any, live: Any, monkeypatch: Any, attempt: int) -> None:
    base, _ = live
    timeline = []
    contexts = []
    pages = []
    original_context = browser.new_context
    source = (Path(__file__).parents[2] / "scripts/swarm_ledger/static/js/events.js").read_text()
    needle = "function onStreamEvent(name, data) {"
    assert source.count(needle) == 1
    source = source.replace(needle, needle + '\n  console.debug("PAGE_STREAM_EVENT " + JSON.stringify({name, data}));')

    def traced_context(**kwargs: Any) -> Any:
        context = original_context(**kwargs)
        contexts.append(context)

        def attach(page: Any) -> None:
            tab = len(pages)
            pages.append(page)
            page.on(
                "request",
                lambda request: timeline.append(
                    {"tab": tab, "kind": "request", "method": request.method, "path": request.url.removeprefix(base)}
                ),
            )

            def console(message: Any) -> None:
                if message.text.startswith("PAGE_STREAM_EVENT "):
                    timeline.append(
                        {"tab": tab, "kind": "event", **json.loads(message.text.removeprefix("PAGE_STREAM_EVENT "))}
                    )

            page.on("console", console)

        context.on("page", attach)
        context.route("**/events.js*", lambda route: route.fulfill(body=source, content_type="application/javascript"))
        return context

    monkeypatch.setattr(browser, "new_context", traced_context)
    outcome = "failed"
    try:
        exercise_tabs(browser, live)
        outcome = "passed"
    finally:
        counts = [
            sum(
                row.get("method") == "GET" and row.get("path", "").endswith("/orders")
                for row in timeline
                if row["tab"] == tab
            )
            for tab in range(len(pages))
        ]
        report = json.dumps({"attempt": attempt, "outcome": outcome, "counts": counts, "timeline": timeline})
        report_dir = Path(os.environ["PROOF_REPORT_DIR"]) / "page-orders"
        report_dir.mkdir(parents=True, exist_ok=True)
        (report_dir / f"attempt-{attempt}.json").write_text(report)
        print("PAGE_ORDER_CAPTURE " + report)
        for context in contexts:
            context.close()
