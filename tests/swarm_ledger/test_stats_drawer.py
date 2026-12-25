import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.swarm_ledger.ledger_page import ledger_state, loaded, serve_modules, shell_html
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser
URL = "http://127.0.0.1:8765/stats-drawer"
DOC = {
    "title": "Stats drawer",
    "overview": "Stats slide in from the right on narrow screens.",
    "phases": [
        {"id": f"p{i}", "title": f"Phase {i}", "description": "Recorded phase", "comments": []} for i in range(8)
    ],
}
SWIPE = """([x0, x1, dy]) => {
  const target = document.getElementById("main-content");
  const touch = (x, y) => new Touch({identifier: 1, target, clientX: x, clientY: y});
  target.dispatchEvent(new TouchEvent("touchstart", {bubbles: true, touches: [touch(x0, 400)], changedTouches: [touch(x0, 400)]}));
  target.dispatchEvent(new TouchEvent("touchend", {bubbles: true, touches: [], changedTouches: [touch(x1, 400 + dy)]}));
  return document.body.classList.contains("stats-open");
}"""


@pytest.fixture
def tab(browser):
    context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
    html = shell_html()
    context.route(
        "**/*",
        lambda route: (
            route.fulfill(json={})
            if "/api/" in route.request.url
            else route.fulfill(body=html, content_type="text/html")
        ),
    )
    serve_modules(context, ledger_state(DOC))
    page = context.new_page()
    page.goto(URL)
    loaded(page)
    page.set_default_timeout(1500)
    yield page
    context.close()


def is_open(tab):
    return tab.evaluate("document.body.classList.contains('stats-open')")


@pytest.mark.browser
def test_the_arrow_opens_and_closes_the_stats_drawer(tab):
    toggle, panel = tab.locator("#stats-toggle"), tab.locator("#stats-column")
    assert toggle.is_visible()
    assert toggle.get_attribute("aria-expanded") == "false"
    assert toggle.get_attribute("aria-label") == "Show stats"
    assert panel.evaluate("el => getComputedStyle(el).visibility") == "hidden"
    toggle.click()
    assert is_open(tab)
    assert toggle.get_attribute("aria-expanded") == "true"
    assert toggle.get_attribute("aria-label") == "Hide stats"
    tab.wait_for_function(
        "() => document.getElementById('stats-column').getBoundingClientRect().right <= innerWidth + 0.5"
    )
    panel.click(position={"x": 40, "y": 40})
    assert is_open(tab)
    toggle.click()
    assert not is_open(tab)


@pytest.mark.browser
def test_escape_and_a_tap_outside_close_the_drawer_without_reaching_the_page(tab):
    toggle = tab.locator("#stats-toggle")
    toggle.click()
    tab.keyboard.press("Escape")
    assert not is_open(tab)
    tab.keyboard.press("Escape")
    assert not is_open(tab)
    toggle.click()
    clicks = tab.evaluate("""() => {
      window.__pageClicks = 0;
      document.getElementById("main-content").addEventListener("click", () => { window.__pageClicks += 1; });
      return window.__pageClicks;
    }""")
    tab.mouse.click(20, 300)
    assert not is_open(tab)
    assert tab.evaluate("window.__pageClicks") == clicks
    tab.mouse.click(20, 300)
    assert tab.evaluate("window.__pageClicks") == clicks + 1


@pytest.mark.browser
def test_a_left_swipe_from_the_right_half_opens_and_a_right_swipe_closes(tab):
    assert not tab.evaluate(SWIPE, [100, 10, 0])
    assert not tab.evaluate(SWIPE, [370, 340, 0])
    assert not tab.evaluate(SWIPE, [370, 200, 150])
    assert tab.evaluate(SWIPE, [370, 200, 0])
    assert tab.evaluate(SWIPE, [100, 20, 0])
    assert not tab.evaluate(SWIPE, [150, 320, 0])


@pytest.mark.browser
def test_the_drawer_closes_and_its_arrow_hides_on_a_wide_screen(tab):
    tab.locator("#stats-toggle").click()
    tab.set_viewport_size({"width": 1440, "height": 900})
    tab.wait_for_function("() => !document.body.classList.contains('stats-open')")
    assert tab.locator("#stats-toggle").is_hidden()
    assert tab.locator("#stats-column").evaluate("el => getComputedStyle(el).position") != "fixed"
    assert not tab.evaluate(SWIPE, [1400, 1200, 0])


@pytest.mark.browser
def test_the_chat_send_button_sends_the_typed_message(tab):
    tab.locator("#chat-fab").click()
    box = tab.locator("#chat-input")
    box.fill("hello from a phone")
    tab.locator("#chat-send").evaluate("el => el.click()")
    assert box.input_value() == ""
    assert tab.locator("#chat-send").get_attribute("type") == "button"


@pytest.fixture
def lab_page(browser: Any) -> Iterator[Callable[[dict | None], Any]]:
    contexts: list[Any] = []

    def open_page(lab: dict | None) -> Any:
        context = browser.new_context(viewport={"width": 1920, "height": 1080})
        contexts.append(context)
        html = shell_html()
        context.route(
            "**/*",
            lambda route: (
                route.fulfill(json={})
                if "/api/" in route.request.url
                else route.fulfill(body=html, content_type="text/html")
            ),
        )
        meta = {"time_left": {"at": 1, "inputs": {}, "calculation": {"lab": lab}}}
        serve_modules(context, ledger_state({**DOC, "_meta": meta}))
        page = context.new_page()
        page.goto(URL)
        loaded(page)
        page.set_default_timeout(1500)
        return page

    yield open_page
    for context in contexts:
        context.close()


@pytest.mark.feature("ledger-stats-lab")
@pytest.mark.browser
def test_the_lab_row_lists_pending_units_and_predicted_wait_per_class_before_the_top_bottleneck(lab_page: Any) -> None:
    now = int(time.time() * 1000)
    classes = [
        {"class": "pull_request", "pending": 3, "predicted_wait_s": 240.0, "verdict_cache_hit_ratio": 0.75},
        {"class": "queue", "pending": 0, "predicted_wait_s": 0.0, "verdict_cache_hit_ratio": None},
        {"class": "backfill", "pending": 2, "predicted_wait_s": None, "verdict_cache_hit_ratio": 2 / 3},
        {"class": "promotion", "pending": 0, "predicted_wait_s": 0.0},
    ]
    page = lab_page({"at": now - 2 * 60_000, "error": "", "error_at": 0, "classes": classes})
    row = page.locator("#stats .lab-capacity")
    assert row.locator("dt").inner_text() == "LAB · 2M AGO"
    assert row.locator("li").all_inner_texts() == [
        "pull request · 3 pending · 4m wait · 75% cache hits",
        "queue · 0 pending · 0m wait · no cache lookups",
        "backfill · 2 pending · no free slot · 67% cache hits",
        "promotion · 0 pending · 0m wait · no cache lookups",
    ]
    parts = row.locator("li").first.locator(".lab-part")
    assert parts.all_inner_texts() == ["pull request ·", "3 pending ·", "4m wait ·", "75% cache hits"]
    assert parts.evaluate_all("spans => spans.map(s => getComputedStyle(s).whiteSpace)") == ["nowrap"] * 4
    assert parts.evaluate_all("spans => spans.map(s => getComputedStyle(s).textOverflow)") == ["ellipsis"] * 4
    assert row.locator("li").first.get_attribute("title") == "pull request · 3 pending · 4m wait · 75% cache hits"
    assert row.locator(".lab-error").count() == 0
    keys = page.eval_on_selector_all("#stats > .stat", "rows => rows.map(r => r.dataset.stat)")
    assert keys[-2:] == ["lab", "top-bottleneck"]
    bounds = row.bounding_box()
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 1920
    assert row.evaluate("e => e.scrollWidth <= e.clientWidth")


@pytest.mark.browser
def test_a_failed_lab_read_names_its_error_and_no_reading_shows_no_lab_row(lab_page: Any) -> None:
    now = int(time.time() * 1000)
    page = lab_page({"at": None, "error": "connection refused", "error_at": now - 60_000, "classes": []})
    row = page.locator("#stats .lab-capacity")
    assert row.locator("dt").inner_text() == "LAB · NEVER"
    assert row.locator("li.lab-error").all_inner_texts() == ["Read failed 1m ago: connection refused"]
    assert row.locator("li").count() == 1
    empty = lab_page(None)
    assert empty.locator("#stats .lab-capacity").count() == 0
    assert empty.locator("#stats > .stat").last.get_attribute("data-stat") == "top-bottleneck"
