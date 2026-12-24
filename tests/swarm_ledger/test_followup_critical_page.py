from typing import Any

import pytest

from scripts.swarm_ledger import new_ledger
from tests.swarm_ledger.ledger_page import chromium, ledger_state, shell_html, show


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.browser
def test_critical_followups_show_a_bare_label_and_keep_ordinary_text() -> None:
    doc: dict[str, Any] = new_ledger.build_doc({"title": "Follow ups", "overview": "Work", "sources": [], "phases": []})
    doc["followups"] = [
        {"id": "ordinary", "text": "Investigate the ordinary follow up", "done": False, "comments": []},
        {"id": "critical", "text": "Restore <service> & access", "done": False, "comments": [], "critical": True},
    ]
    with chromium() as browser:
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        page = context.new_page()
        show(page, shell_html(), ledger=ledger_state(doc))
        critical = page.locator("#item-followups-critical .text")
        critical.wait_for(state="attached")
        assert critical.inner_text() == "Critical: Restore <service> & access"
        assert page.locator("#item-followups-ordinary .text").inner_text() == "Investigate the ordinary follow up"
        assert critical.locator("service").count() == 0
        assert page.get_by_role("checkbox", name="Critical: Restore <service> & access").count() == 1
        assert doc["followups"][1]["text"] == "Restore <service> & access"
        context.close()
