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

    context.add_init_script("""(() => {
        const original = window.fetch;
        window.__readProbeFetch = [];
        window.fetch = async function (...args) {
            const url = new URL(args[0] instanceof Request ? args[0].url : String(args[0]), location.href).href;
            const started = performance.now();
            let status = null, error = null;
            try {
                const response = await Reflect.apply(original, this, args);
                status = response.status;
                return response;
            } catch (failure) {
                error = String(failure);
                throw failure;
            } finally {
                if (url.includes('/api/v1/ledgers/') && url.includes('/swarm/')) {
                    window.__readProbeFetch.push({url, part: url.split('/swarm/')[1],
                        started, ended: performance.now(), duration: performance.now() - started,
                        status, error, canceled: false});
                }
            }
        };
    })();""")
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
        resources.extend({**row, "navigation": navigation} for row in page.tab.evaluate("window.__readProbeFetch"))
    context.close()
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
    assert calls and resources
    failed = {row["part"] for row in resources if not row["canceled"] and (row["error"] or (row["status"] or 0) >= 400)}
    assert len(failed) >= 13, resources
    assert all(call["outcome"] == "Unreachable" for call in calls)
