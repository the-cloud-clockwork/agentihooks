"""On the swarm tab the page asks for its swarm tables before its ledger: the ledger reads, the other swarm parts and
the operator orders wait until the table reads answered, or until the cap; off the tab nothing waits."""

import json
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.swarm_ledger.ledger_page import (
    SWARM_CALLS,
    fulfill_events,
    is_events,
    ledger_state,
    loaded,
    serve_modules,
    served_ledger,
    shell_html,
)
from tests.swarm_ledger.test_swarm_layout import DOC, NOW_S, URL, status
from tests.swarm_ledger.test_swarm_layout import browser as chromium_browser

browser = chromium_browser
TABLES = ("config", "tasks", "agents", "quota")
AFTER_TABLES = {"sections/meta", "tasks", "swarm/doctor", "orders"}
CAP_MS = 1500


def table(url: str) -> bool:
    path = urlsplit(url).path
    return path.endswith("/api/v1/hives") or path.partition("/swarm/")[2] in TABLES


def frame(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


SNAPSHOT = frame("snapshot", {"ledger": served_ledger(ledger_state(DOC)), "swarm": status()})
CHANGED_LEDGER = SNAPSHOT + frame("ledger", {"rev": 3})


def later(url: str) -> str:
    parts = urlsplit(url)
    name = parts.path.rsplit("/", 1)[1]
    part = parts.path.partition("/swarm/")[2]
    if "/sections/" in parts.path:
        return f"sections/{name}"
    if "state=open" in parts.query or name == "orders":
        return name
    return f"swarm/{part}" if part and "/" not in part and part not in (*TABLES, *SWARM_CALLS) else ""


class HeldTablesPage:
    def __init__(self, browser: Any, tab: str = "#swarm", stream: str = "") -> None:
        self.stream = stream
        self.asked: list[str] = []
        self.held: list[Any] = []
        self.holding = True
        self.errors: list[str] = []
        html = shell_html()
        self.context = browser.new_context(viewport={"width": 1440, "height": 2400})
        self.context.clock.install(time=NOW_S - 1)
        self.context.clock.pause_at(NOW_S)
        self.context.route("**/*", lambda route: self.route(route, html))
        serve_modules(self.context)
        self.tab = self.context.new_page()
        self.tab.on("pageerror", lambda error: self.errors.append(str(error)))
        self.tab.goto(URL + tab)

    def route(self, route: Any, html: str) -> None:
        url = route.request.url
        if table(url):
            if self.holding:
                self.held.append(route)
            else:
                self.answer(route)
            return
        if name := later(url):
            self.asked.append(name)
        if name == "orders":
            route.fulfill(json={"data": [], "revision": "r", "next_cursor": None})
        elif self.stream and urlsplit(url).path.endswith("/events"):
            route.fulfill(body=self.stream, content_type="text/event-stream")
        elif is_events(url):
            fulfill_events(route, ledger_state(DOC), status())
        elif url.startswith(URL):
            route.fulfill(body=html, content_type="text/html")
        else:
            route.abort()

    def answer(self, route: Any) -> None:
        if urlsplit(route.request.url).path.endswith("/api/v1/hives"):
            route.fulfill(json={"data": [], "revision": "r"})
        else:
            fulfill_events(route, ledger_state(DOC), status())

    def release(self) -> None:
        self.holding = False
        for route in self.held:
            self.answer(route)

    def wait(self, met: Callable[[], bool], limit_s: float = 5.0) -> bool:
        ends = time.monotonic() + limit_s
        while not met() and time.monotonic() < ends:
            self.tab.wait_for_timeout(20)
        return met()

    def settle(self) -> None:
        for _ in range(2):
            self.tab.evaluate("() => fetch('/api/v1/after-the-reads').then(() => null, () => null)")

    def tables_asked(self) -> bool:
        return len(self.held) == len(TABLES) + 1

    def rest_asked(self) -> bool:
        return set(self.asked) >= AFTER_TABLES


Opened = Callable[..., HeldTablesPage]


@pytest.fixture
def held_page(browser: Any) -> Iterator[Opened]:
    pages: list[HeldTablesPage] = []

    def make(tab: str = "#swarm", stream: str = "") -> HeldTablesPage:
        pages.append(HeldTablesPage(browser, tab, stream))
        return pages[-1]

    yield make
    for page in pages:
        page.context.close()


@pytest.mark.feature("swarm-tables-asked-first")
@pytest.mark.browser
def test_on_the_swarm_tab_the_ledger_is_asked_for_only_once_the_tables_answered(held_page: Opened) -> None:
    page = held_page()
    assert page.wait(page.tables_asked), page.held
    page.settle()
    assert page.asked == []
    page.release()
    assert page.wait(page.rest_asked), page.asked
    assert page.errors == []


@pytest.mark.feature("swarm-tables-asked-first")
@pytest.mark.browser
def test_tables_that_do_not_answer_hold_the_ledger_until_the_cap_and_no_longer(held_page: Opened) -> None:
    page = held_page()
    assert page.wait(page.tables_asked), page.held
    page.tab.clock.run_for(CAP_MS - 100)
    page.settle()
    assert page.asked == []
    page.tab.clock.run_for(200)
    assert page.wait(page.rest_asked), page.asked
    assert page.errors == []


@pytest.mark.feature("swarm-tables-asked-first")
@pytest.mark.browser
def test_a_change_from_the_stream_starts_no_ledger_read_before_the_tables_answered(held_page: Opened) -> None:
    page = held_page(stream=CHANGED_LEDGER)
    assert page.wait(page.tables_asked), page.held
    loaded(page.tab)
    page.settle()
    assert page.asked == []
    page.release()
    assert page.wait(page.rest_asked), page.asked
    assert page.errors == []


@pytest.mark.feature("swarm-tables-asked-first")
@pytest.mark.browser
def test_off_the_swarm_tab_the_ledger_is_asked_for_at_once(held_page: Opened) -> None:
    page = held_page(tab="")
    assert page.wait(page.rest_asked), page.asked
    assert page.errors == []
