import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.swarm_ledger.ledger_page import fulfill_events, is_events, serve_modules, shell_html
from tests.swarm_ledger.test_page_events import DOC, SWARM, URL
from tests.swarm_ledger.test_page_events import browser as browser


@pytest.mark.feature("ledger-orders-panel")
@pytest.mark.browser
def test_cold_start_revision_frame_keeps_each_tabs_required_orders_reads(browser: Any) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script("""(() => {
      const read = window.fetch;
      window.ordersSettled = 0;
      window.fetch = async (...args) => {
        const path = new URL(args[0], location.href).pathname;
        if (path.endsWith('/events')) {
          return new Response(new ReadableStream({start(controller) {
            window.sendFrame = async (frame) => {
              controller.enqueue(new TextEncoder().encode(`event: ${frame.name}\ndata: ${JSON.stringify(frame.data)}\n\n`));
              await new Promise(resolve => setTimeout(resolve, 0));
            };
          }}), {headers: {'Content-Type': 'text/event-stream'}});
        }
        const response = await read(...args);
        if (path.endsWith('/orders')) {
          const json = response.json.bind(response);
          response.json = async () => {
            const value = await json();
            window.ordersSettled++;
            return value;
          };
        }
        return response;
      };
    })();""")
    pages = []
    counts = [0, 0]
    docs = [{**DOC, "title": "Cold replay", "_meta": {**DOC.get("_meta", {}), "rev": rev}} for rev in (0, 1)]

    def route(request: Any) -> None:
        url = request.request.url
        if urlsplit(url).path.endswith("/orders"):
            counts[pages.index(request.request.frame.page)] += 1
            return request.fulfill(json={"data": []})
        if is_events(url):
            return fulfill_events(request, docs[pages.index(request.request.frame.page)], SWARM)
        if url.startswith(URL):
            return request.fulfill(body=shell_html(), content_type="text/html")
        return request.abort()

    context.route("**/*", route)
    serve_modules(context)
    try:
        for _ in range(2):
            page = context.new_page()
            pages.append(page)
            page.goto(URL)
            page.wait_for_function(
                "() => window.sendFrame && document.querySelector('#title').textContent === 'Cold replay'"
            )
        frames = json.loads(Path(__file__).with_name("page_orders_frames.json").read_text())
        expected = [0, 0]
        for frame in frames:
            tab = frame["tab"]
            if frame["name"] == "open" and frame["data"] == {"rev": 1}:
                docs[tab]["_meta"]["rev"] = 1
            expected[tab] += 1
            pages[tab].evaluate("frame => window.sendFrame(frame)", frame)
            pages[tab].wait_for_function("count => window.ordersSettled === count", arg=expected[tab])
            assert counts == expected
        assert counts == [4, 3]
        for page in pages:
            page.evaluate("() => window.sendFrame({name: 'heartbeat', data: {}})")
        assert counts == [4, 3]
    finally:
        context.close()
