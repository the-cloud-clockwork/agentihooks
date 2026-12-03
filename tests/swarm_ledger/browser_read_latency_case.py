import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger import test_swarm_resize as resize

browser = resize.browser
base = pytest.fixture(scope="function" if os.environ.get("READ_PROBE_SERVER_SCOPE") == "function" else "module")(
    getattr(resize.base, "__wrapped__")
)
visit = resize.visit


@pytest.mark.parametrize("sample", range(2))
def test_read_requests(visit: Any, browser: Any, monkeypatch: Any, sample: int) -> None:
    calls = []
    lock = threading.Lock()
    original = resize.packaged_server.swarm_part

    def measured(slug: str, name: str) -> Any:
        start = time.monotonic()
        cpu = time.thread_time()
        outcome = "ok"
        try:
            return original(slug, name)
        except Exception as error:
            outcome = type(error).__name__
            raise
        finally:
            with lock:
                calls.append(
                    {
                        "part": name,
                        "start": start,
                        "wall": time.monotonic() - start,
                        "cpu": time.thread_time() - cpu,
                        "outcome": outcome,
                    }
                )

    monkeypatch.setattr(resize.packaged_server, "swarm_part", measured)
    resources = []
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    context.add_init_script(f"Date.now = () => {resize.NOW_MS};")

    def finished(request: Any) -> None:
        if "/api/v1/ledgers/" not in request.url or "/swarm/" not in request.url:
            return
        timing = request.timing
        response = request.response()
        assert response is not None
        resources.append(
            {
                "part": request.url.split("/swarm/", 1)[1],
                "duration": timing["responseEnd"],
                "ttfb": timing["responseStart"] - timing["requestStart"],
                "status": response.status,
                "timing": timing,
            }
        )

    context.on("requestfinished", finished)
    start = time.monotonic()
    page = visit(context=context)
    opened = time.monotonic() - start
    for navigation in range(2):
        if navigation:
            page.reload()
        page.tab.wait_for_function(
            """async () => {
            const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
            const reads = await import(new URL('read_state.js', main));
            const names = reads.readNames('swarm/');
            return names.length >= 13 && names.every(name => !reads.readPending(name));
        }""",
            timeout=60000,
        )
    context.close()
    assert calls and resources
    assert len({row["part"] for row in resources if row["status"] == 503}) >= 13
    assert all(call["outcome"] == "Unreachable" for call in calls)
    folder = Path(os.environ["READ_PROBE_OUTPUT"])
    folder.mkdir(parents=True, exist_ok=True)
    report = {
        "mode": os.environ["READ_PROBE_MODE"],
        "module": Path(__file__).name,
        "sample": sample,
        "pid": os.getpid(),
        "opened": opened,
        "wall": time.monotonic() - start,
        "calls": calls,
        "resources": resources,
    }
    (folder / f"{Path(__file__).stem}-{sample}.json").write_text(json.dumps(report))
