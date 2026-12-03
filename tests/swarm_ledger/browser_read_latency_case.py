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
def test_read_requests(visit: Any, monkeypatch: Any, sample: int) -> None:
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
    start = time.monotonic()
    page = visit()
    opened = time.monotonic() - start
    resources = []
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
        resources.extend(
            page.tab.evaluate("""() => performance.getEntriesByType('resource')
            .filter(entry => entry.name.includes('/swarm/'))
            .map(entry => ({part: new URL(entry.name).pathname.split('/swarm/')[1],
                duration: entry.duration, ttfb: entry.responseStart - entry.requestStart,
                transfer: entry.transferSize, body: entry.encodedBodySize, status: entry.responseStatus}))""")
        )
    assert calls and resources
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
