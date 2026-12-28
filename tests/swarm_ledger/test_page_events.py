import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.joined_server import JoinedServer
from tests.swarm_ledger.ledger_page import MODULES, fulfill_events, is_events, open_body, serve_modules, shell_html
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser
from tests.swarm_ledger.test_patch import CASES
from tests.swarm_ledger.test_tabs import DOC, SWARM, URL

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"
sys.path.insert(0, str(SCRIPTS))
from scripts.swarm_ledger import ledger_core as core  # noqa: E402
from scripts.swarm_ledger import ledger_server as server  # noqa: E402
from scripts.swarm_ledger import new_ledger  # noqa: E402
from scripts.swarm_ledger.events import Hub, patch, stream  # noqa: E402
from tests.swarm_ledger import legacy_page  # noqa: E402
from tests.swarm_ledger.ledger_front import Front  # noqa: E402

browser = chromium_browser
ROOT = Path(__file__).resolve().parents[2]
SLUG = "pageevents-2026-01-01"


@pytest.mark.browser
def test_the_page_applies_every_patch_the_server_builds_to_the_same_value(browser):
    page = browser.new_page()
    source = (MODULES / "patch.js").read_text(encoding="utf-8").replace("export function", "function")
    cases = [[old, new, patch.diff(old, new)] for old, new in CASES if not patch.same(old, new)]
    results = page.evaluate(
        "([source, cases]) => { const applyPatch = new Function(source + '; return applyPatch;')();"
        " return cases.map(([old, , change]) => applyPatch(old, change)); }",
        [source, cases],
    )
    page.close()
    assert results == [new for _, new, _ in cases]


def streamed(url: str) -> bool:
    return urlsplit(url).path.endswith("/events")


def stub_page(browser: Any, answers: list[Any], tab: str = "") -> tuple[Any, Any, list[dict[str, Any]]]:
    """Open the page with events answered from a list: a status code, or a (ledger, swarm) open frame."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    html = shell_html()
    seen = []
    served = next(answer[0] for answer in answers if not isinstance(answer, int))

    def route(request):
        url = request.request.url
        if is_events(url) and not streamed(url):
            return fulfill_events(request, served)
        if is_events(url):
            seen.append({"url": url, "headers": request.request.headers})
            answer = answers[min(sum(streamed(r["url"]) for r in seen), len(answers)) - 1]
            if isinstance(answer, int):
                return request.fulfill(status=answer, body="{}", content_type="application/json")
            ledger, swarm, cursor = answer
            body = open_body(ledger, swarm).replace("id: c0", f"id: {cursor}")
            return request.fulfill(body=body, content_type="text/event-stream")
        if url.startswith(URL):
            return request.fulfill(body=html, content_type="text/html")
        seen.append({"url": url, "headers": request.request.headers})
        return request.abort()

    context.route("**/*", route)
    serve_modules(context)
    page = context.new_page()
    page.goto(URL + tab)
    return context, page, seen


@pytest.mark.feature("ledger-orders-panel")
@pytest.mark.browser
def test_the_page_sends_its_cursor_in_a_header_and_reloads_without_it_after_410(browser: Any) -> None:
    doc = {**DOC, "_meta": {"rev": 3}}
    context, page, seen = stub_page(browser, [(doc, SWARM, "first"), 410, (doc, SWARM, "second")])
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'running'")
    for _ in range(80):
        if sum(streamed(r["url"]) for r in seen) >= 4:
            break
        page.wait_for_timeout(100)
    context.close()
    events = [r for r in seen if streamed(r["url"])]
    assert [r["headers"].get("last-event-id") for r in events[:4]] == [None, "first", None, "second"]
    assert all(r["url"].endswith("/api/v1/ledgers/__LEDGER_SLUG__/events") for r in events)
    assert all("token" not in r["url"].lower() and not r["headers"].get("x-ledger-token") for r in events)
    assert sorted(r["url"] for r in seen if "/api/" in r["url"] and not is_events(r["url"])) == [
        "http://ledger.test/api/__LEDGER_SLUG__/session",
        "http://ledger.test/api/v1/layout",
        "http://ledger.test/api/v1/ledgers/__LEDGER_SLUG__/life",
        "http://ledger.test/api/v1/ledgers/__LEDGER_SLUG__/orders",
        "http://ledger.test/api/v1/ledgers/__LEDGER_SLUG__/swarm/models",
    ]


@pytest.mark.browser
def test_a_failed_stream_marks_the_page_offline_and_the_next_snapshot_recovers_it(browser):
    doc = {**DOC, "_meta": {"rev": 3}}
    context, page, _ = stub_page(browser, [503, (doc, SWARM, "back")])
    page.wait_for_function("() => document.querySelector('#swarm-note').textContent.includes('Could not read')")
    assert "offline" in page.locator("#status").get_attribute("class")
    page.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'running'", timeout=5000)
    page.wait_for_function("() => !document.querySelector('#status').className.includes('offline')")
    assert page.locator("#swarm-note").text_content() == ""
    context.close()


@pytest.fixture
def live(browser: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, dict[str, Any]]]:
    content = {"title": "Events", "overview": "o", "sources": [], "phases": [], "questions": [], "followups": []}
    html_path, json_path = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content, "swarm"), SLUG, 8765), encoding="utf-8")
    json_path.unlink(missing_ok=True)
    core.sync(SLUG)
    httpd = JoinedServer(("127.0.0.1", 0), Front)
    hosts = {f"127.0.0.1:{httpd.server_address[1]}"}
    status = {"value": {**SWARM, "config": {**SWARM["config"], "state": "running"}}}
    monkeypatch.setattr(server, "HUB", Hub())
    monkeypatch.setattr(server, "ALLOWED_HOSTS", hosts)
    monkeypatch.setattr(server, "ALLOWED_ORIGINS", {f"http://{host}" for host in hosts})
    monkeypatch.setattr(server, "swarm_status", lambda slug, state=None: status["value"])
    monkeypatch.setattr(stream, "HEARTBEAT_S", 0.5)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", status
    for context in browser.contexts:
        context.close()
    httpd.shutdown()
    server.HUB.drain()
    httpd.server_close()


def note(n):
    return {"op": "add", "thread": "notes", "id": f"n-{n}", "text": f"streamed note {n}"}


@pytest.mark.feature("ledger-orders-panel")
@pytest.mark.parametrize("_iteration", range(30))
@pytest.mark.browser
def test_tabs_get_ledger_and_swarm_changes_without_polling_the_document(
    browser: Any, live: Any, _iteration: int
) -> None:
    base, status = live
    server.HUB.open(
        SLUG,
        lambda: {
            **server.stream_resources(SLUG),
            "ledger": server.ledger_view(server.repository.export_document(SLUG), SLUG),
        },
    )
    server.HUB.close(SLUG)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script("""(() => {
      const read = window.fetch;
      window.orderReads = {pending: 0, settled: 0};
      window.pendingReads = 0;
      window.fetch = async (...args) => {
        const path = new URL(args[0], location.href).pathname;
        if (path.endsWith('/events')) return read(...args);
        const orders = path.endsWith('/orders');
        if (orders) window.orderReads.pending++;
        window.pendingReads++;
        const response = await read(...args);
        window.pendingReads--;
        if (!orders) return response;
        const parse = response.json.bind(response);
        response.json = async () => {
          const value = await parse();
          window.orderReads.pending--;
          window.orderReads.settled++;
          return value;
        };
        return response;
      };
    })();""")
    requests = []
    context.on("request", lambda r: requests.append((r.method, r.url.removeprefix(base))))
    tabs = [context.new_page(), context.new_page()]
    for tab in tabs:
        tab.clock.install()
        tab.goto(f"{base}/{SLUG}")
        tab.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'running'")
        tab.wait_for_function("() => window.orderReads.settled === 1 && window.orderReads.pending === 0")
    assert server.HUB.channels[SLUG].subscribers == 2
    server.repository.apply_ops(SLUG, ops=[note(1)])
    status["value"] = {**status["value"], "config": {**status["value"]["config"], "state": "paused"}}
    server.sample_streams()
    for tab in tabs:
        tab.wait_for_function("() => document.body.textContent.includes('streamed note 1')", timeout=5000)
        tab.wait_for_function("() => document.querySelector('#swarm-state').textContent === 'paused'", timeout=5000)
        tab.wait_for_function("() => window.orderReads.settled === 3 && window.orderReads.pending === 0")
    orders_path = f"/api/v1/ledgers/{SLUG}/orders"
    orders_reads = [method for method, path in requests if path == orders_path]
    assert 2 <= len(orders_reads) <= 6
    assert set(orders_reads) == {"GET"}
    server.repository.apply_ops(SLUG, ops=[note(2)])
    server.sample_streams()
    for tab in tabs:
        tab.wait_for_function("() => document.body.textContent.includes('streamed note 2')", timeout=5000)
        tab.wait_for_function("() => window.orderReads.settled === 4 && window.orderReads.pending === 0")
        tab.clock.fast_forward(3000)
        tab.wait_for_function("() => window.pendingReads === 0 && window.orderReads.pending === 0")
    assert len([method for method, path in requests if path == orders_path]) == 8
    reads = [
        (method, path)
        for method, path in requests
        if path.startswith("/api/") and path not in ("/api/v1/layout", orders_path)
    ]
    ledger = f"/api/v1/ledgers/{SLUG}"
    assert [path for _, path in reads if path == f"{ledger}/life"] == [f"{ledger}/life"] * 2
    allowed = {f"{ledger}/{part}" for part in ("events", "life", "summary", "swarm", "swarm/models")}
    allowed.update(
        f"{ledger}/sections/{name}"
        for name in (
            "priorities",
            "questions",
            "notes",
            "chat",
            "artifacts",
            "artifact_trash",
            "sources",
            "plans",
            "marks",
            "phase_status",
            "meta",
        )
    )
    allowed.update(f"{ledger}/swarm/{name}" for name in status["value"])
    assert [path for _, path in reads if path.split("?")[0] == f"{ledger}/events"] == [f"{ledger}/events"] * 2
    assert all(
        path.split("?")[0] in allowed
        or path in ("/api/v1/tips", f"/api/{SLUG}/session")
        or "?state=open&" in path
        or (path.startswith(f"{ledger}/swarm/") and "limit=100" in path)
        for _, path in reads
    ), reads
    assert ("GET", ledger) not in reads
    context.close()
    for _ in range(100):
        if not server.HUB.watched():
            break
        time.sleep(0.05)
    assert server.HUB.watched() == []


@pytest.mark.browser
def test_a_page_recovers_a_burst_in_one_stream_and_matches_a_fresh_reload(browser, live, monkeypatch):
    base, _ = live
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    hub = server.HUB
    hub.retained = 1
    waiting, release = threading.Event(), threading.Event()
    original_wait = hub.wait

    def held_wait(slug, seq, timeout):
        if not waiting.is_set():
            waiting.set()
            if not release.wait(10):
                raise TimeoutError("burst was never released")
        return original_wait(slug, seq, timeout)

    monkeypatch.setattr(hub, "wait", held_wait)
    try:
        page.goto(f"{base}/{SLUG}")
        assert waiting.wait(10)
        for n in range(8):
            server.repository.apply_ops(SLUG, ops=[note(n)])
        release.set()
        page.wait_for_function("() => document.body.textContent.includes('streamed note 7')", timeout=10000)
        for n in range(8):
            assert page.locator("#notes").get_by_text(f"streamed note {n}", exact=True).count() == 1
        assert [url for url in requests if url.endswith(f"/{SLUG}/events")] == [f"{base}/api/v1/ledgers/{SLUG}/events"]
        fresh = context.new_page()
        fresh.goto(f"{base}/{SLUG}")
        fresh.wait_for_function("() => document.body.textContent.includes('streamed note 7')", timeout=10000)
        for n in range(8):
            assert fresh.locator("#notes").get_by_text(f"streamed note {n}", exact=True).count() == 1
    finally:
        release.set()
        context.close()


HELD_LOAD = """(() => {
  const read = window.fetch;
  const frames = __FRAMES__;
  let orders = 0, taken;
  const framesTaken = new Promise((resolve) => { taken = resolve; });
  window.notesRead = 0;
  window.loadHeld = true;
  window.fetch = async (...args) => {
    const path = new URL(args[0], location.href).pathname;
    if (path.endsWith('/orders') && ++orders === frames) taken();
    const response = await read(...args);
    if (path.endsWith('/sections/notes')) window.notesRead++;
    if (path.endsWith('/notifications') && window.loadHeld) {
      await framesTaken;
      window.loadHeld = false;
    }
    return response;
  };
})();"""


def hold_load(page: Any, frames: int) -> None:
    """Keep the page's first load running until it took this many open frames; it reads the orders once per frame."""
    page.add_init_script(HELD_LOAD.replace("__FRAMES__", str(frames)))


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_a_burst_recovered_while_the_first_load_runs_is_read_again(
    browser: Any, live: tuple[str, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, _ = live
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    hold_load(page, 2)
    hub = server.HUB
    hub.retained = 1
    release = threading.Event()
    original_wait = hub.wait

    def held_wait(slug: str, seq: int, timeout: float) -> Any:
        if not release.wait(10):
            raise TimeoutError("burst was never released")
        return original_wait(slug, seq, timeout)

    monkeypatch.setattr(hub, "wait", held_wait)
    try:
        page.goto(f"{base}/{SLUG}")
        page.wait_for_function("() => window.notesRead === 1", timeout=10000)
        for n in range(8):
            server.repository.apply_ops(SLUG, ops=[note(n)])
        assert page.evaluate("window.loadHeld")
        release.set()
        page.wait_for_function("() => document.body.textContent.includes('streamed note 7')", timeout=10000)
        for n in range(8):
            assert page.locator("#notes").get_by_text(f"streamed note {n}", exact=True).count() == 1
        assert page.evaluate("window.notesRead") == 2
    finally:
        release.set()
        context.close()


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_the_first_frame_of_a_page_makes_its_load_read_no_part_twice(
    browser: Any, live: tuple[str, dict[str, Any]]
) -> None:
    base, _ = live
    server.HUB.open(
        SLUG,
        lambda: {
            **server.stream_resources(SLUG),
            "ledger": server.ledger_view(server.repository.export_document(SLUG), SLUG),
        },
    )
    server.HUB.close(SLUG)
    context = browser.new_context(viewport={"width": 1920, "height": 1080})
    page = context.new_page()
    hold_load(page, 1)
    page.goto(f"{base}/{SLUG}")
    page.wait_for_function("() => window.notesRead > 0 && !window.loadHeld", timeout=10000)
    page.wait_for_timeout(1000)
    assert page.evaluate("window.notesRead") == 1
    context.close()
