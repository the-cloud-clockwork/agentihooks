from typing import Any

import pytest

from tests.swarm_ledger.test_hives_panel import HivesPage, hive
from tests.swarm_ledger.test_swarm_layout import browser as chromium_browser
from tests.swarm_ledger.test_swarm_layout import status

browser = chromium_browser

DAY_MS = 24 * 3600 * 1000
ENDS = 1_798_970_400_000
TIMEOUT, CAPTCHA = "the browser authorization ended in timeout", "the browser authorization ended in captcha"


def _login(slot: int, account: str, **fields: object) -> dict[str, object]:
    return {"harness": "claude", "account": account, "slot": slot, "week_left": 50.0, **fields}


def _page(browser: Any, monkeypatch: pytest.MonkeyPatch, hives: list[dict[str, Any]]) -> HivesPage:
    monkeypatch.setattr("tests.swarm_ledger.test_hives_panel.HIVES", hives)
    page = HivesPage(browser, status(), 1920)
    page.tab.locator("#swarm-hives tr#hive-desk").wait_for(timeout=3000)
    return page


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.browser
def test_the_hives_panel_shows_one_row_for_each_login_slot_with_its_end_and_last_try(
    browser: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = [
        _login(3, "three", ends=ENDS + DAY_MS),
        _login(1, "one", ends=ENDS, tried=ENDS - 5 * DAY_MS, result=CAPTCHA),
    ]
    pod = [_login(1, "one", ends=ENDS - DAY_MS, tried=ENDS - 6 * DAY_MS, result=TIMEOUT), _login(2, "two")]
    page = _page(browser, monkeypatch, [hive("desk", True, master_logins=desk), hive("pod", True, master_logins=pod)])
    try:
        heads = [text.lower() for text in page.tab.locator("#logins-table th").all_text_contents()]
        assert heads == ["login slot", "account", "ends", "last try", "result"]
        rows = page.table("swarm-logins")
        assert [(row[0], row[1], row[4]) for row in rows] == [("1", "one", CAPTCHA), ("3", "three", "—")]
        shown = "at => new Date(at).toLocaleDateString([], { month: 'short', day: 'numeric' })"
        assert rows[0][2].startswith(page.tab.evaluate(shown, ENDS))
        assert rows[0][3].startswith(page.tab.evaluate(shown, ENDS - 5 * DAY_MS))
        assert rows[1][3] == "—"
        assert page.tab.locator("#logins-table th:not(:last-child) .col-grip").count() == 4
        scroll = page.tab.eval_on_selector("#hives-box .sw-scroll", "s => [s.scrollWidth, s.clientWidth]")
        assert scroll[0] <= scroll[1]
        assert page.errors == []
    finally:
        page.context.close()


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.browser
def test_no_login_table_shows_while_no_hive_reports_an_end_or_a_try(
    browser: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _page(browser, monkeypatch, [hive("desk", True, master_logins=[_login(2, "two")]), hive("pod", True)])
    try:
        assert not page.tab.locator("#logins-table").is_visible()
        assert page.errors == []
    finally:
        page.context.close()
