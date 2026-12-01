"""The swarm page load never fetches the history collection: no page script shows it."""

from urllib.parse import urlsplit

from tests.swarm_ledger.ledger_page import serve_modules, shell_html
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser
URL = "http://ledger.test/history-fetch"
AGENTS_PAGE = {"data": [{"name": "a1"}], "revision": "ra", "next_cursor": None}
HISTORY_PAGE = {"data": [{"name": "h1"}], "revision": "rh", "next_cursor": None}
BARE_SWARM = {
    "data": {"config": {"state": "running"}},
    "revision": "r",
    "collections": ["history", "agents"],
    "parts": ["config"],
}


def test_a_swarm_page_load_fetches_no_history_rows(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    requested = []

    def route(request):
        path = urlsplit(request.request.url).path
        if path.endswith("/events"):
            return request.fulfill(
                body='id: c0\nevent: open\ndata: {"rev": null, "swarm": null}\n\n', content_type="text/event-stream"
            )
        if path.endswith("/swarm/history"):
            requested.append("history")
            return request.fulfill(json=HISTORY_PAGE)
        if path.endswith("/swarm/agents"):
            requested.append("agents")
            return request.fulfill(json=AGENTS_PAGE)
        if path.endswith("/swarm"):
            return request.fulfill(json=BARE_SWARM)
        if request.request.url.startswith(URL):
            return request.fulfill(body=shell_html(), content_type="text/html")
        request.abort()

    context.route("**/*", route)
    serve_modules(context)
    page = context.new_page()
    with page.expect_request(lambda r: urlsplit(r.url).path.endswith("/swarm/agents"), timeout=5000):
        page.goto(URL)
    context.close()
    assert "agents" in requested
    assert "history" not in requested
