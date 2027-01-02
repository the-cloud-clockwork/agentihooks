from typing import Any

import pytest

from scripts.swarm_ledger import new_ledger
from tests.swarm_ledger.ledger_page import chromium, ledger_state, shell_html, show


@pytest.mark.feature("flake-follow-up-names-its-runs")
@pytest.mark.browser
def test_flake_evidence_is_visible_safe_and_leaves_old_items_unchanged() -> None:
    doc: dict[str, Any] = new_ledger.build_doc({"title": "Flakes", "overview": "Work", "sources": [], "phases": []})
    url = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs/31"
    rows = [
        {
            "source": "actions",
            "run": "31",
            "url": url,
            "at": "2027-01-02T18:00:00Z",
            "message": "Timeout <script> & failed",
        },
        {"source": "lab", "run": "unit-new", "url": "none", "at": "none", "message": "none"},
    ]
    doc["followups"] = [
        {"id": "ordinary", "text": "Repair ordinary test", "done": False, "comments": []},
        {
            "id": "evidence",
            "text": "Repair flaky test",
            "done": False,
            "comments": [],
            "runs": {"attempts": rows, "omitted": 2},
        },
    ]
    with chromium() as browser:
        for width in (1920, 390):
            context = browser.new_context(viewport={"width": width, "height": 1080})
            page = context.new_page()
            show(page, shell_html(), ledger=ledger_state(doc))
            item = page.locator("#item-followups-evidence")
            block = item.locator(".flake-runs")
            block.wait_for(state="attached")
            assert "Timeout <script> & failed" in block.inner_text()
            assert "unit-new" in block.inner_text()
            assert "time: none" in block.inner_text()
            assert "message: none" in block.inner_text()
            assert "2 more attempts omitted" in block.inner_text()
            assert block.locator("script, details").count() == 0
            assert block.get_by_role("link").get_attribute("href") == url
            assert block.get_by_role("link").get_attribute("rel") == "noopener noreferrer"
            assert page.get_by_role("checkbox", name="Repair flaky test", exact=True).count() == 1
            assert page.locator("#item-followups-ordinary .text").inner_text() == "Repair ordinary test"
            assert page.locator("#item-followups-ordinary .flake-runs").count() == 0
            context.close()
