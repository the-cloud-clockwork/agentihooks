"""Throwaway: the orders that fail the lost swarm test, forced, and what its natural runs meet; removed before the landing."""

from __future__ import annotations

import inspect
import multiprocessing
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger import test_stream_swarm_parts as parts

pytestmark = [pytest.mark.browser]
browser = parts.browser
live = parts.live
JS = parts.EVENTS_JS.parent
CASE = parts.test_a_part_read_that_ends_after_the_swarm_was_lost_leaves_it_marked_as_lost
ANSWERED = ({"status": 200, "json": {"data": [{"name": "engineer readable", "lane": "eng"}]}}, "engineer readable")
FAILED = ({"status": 503, "body": "temporarily unavailable"}, "unreadable")
ANSWERS = pytest.mark.parametrize("answer", [ANSWERED, FAILED], ids=["answered", "failed"])
REASONS = pytest.mark.parametrize("reason", [None, ""], ids=["stream", "no-reason"])
HOLD_SESSION = """hold => {
  const real = window.fetch;
  window.fetch = (url, options) => !String(url).endsWith('/session') ? real(url, options)
    : new Promise(done => {
        if (hold.click) addEventListener('click', done, { once: true, capture: true });
        setTimeout(done, hold.ms);
      }).then(() => real(url, { ...options, signal: undefined }));
}"""
KERNEL = ("ListenOverflows", "ListenDrops", "TCPTimeouts", "TCPSynRetrans", "TCPAbortOnData")


class Prepared:
    """The browser fixture whose contexts are prepared before the test opens its page."""

    def __init__(self, real: Any, prepare: Callable[[Any], None]) -> None:
        self.real, self.prepare = real, prepare

    def new_context(self, **options: Any) -> Any:
        context = self.real.new_context(**options)
        self.prepare(context)
        return context


def held_session(click: bool, ms: int) -> Callable[[Any], None]:
    script = f"({HOLD_SESSION})({{ click: {str(click).lower()}, ms: {ms} }})"
    return lambda context: context.add_init_script(script)


def kernel() -> dict[str, int]:
    lines = [line.split() for line in Path("/proc/net/netstat").read_text().splitlines() if line.startswith("TcpExt:")]
    found = dict(zip(lines[0][1:], map(int, lines[1][1:]), strict=True))
    return {name: found.get(name, -1) for name in KERNEL}


def burn(until: float) -> None:
    while time.time() < until:
        pass


@pytest.fixture
def burners(request: pytest.FixtureRequest) -> Iterator[None]:
    running = [
        multiprocessing.Process(target=burn, args=(time.time() + 45,), daemon=True) for _ in range(request.param)
    ]
    for process in running:
        process.start()
    yield
    for process in running:
        process.kill()
        process.join()


@REASONS
@ANSWERS
def test_the_tabs_are_wired_after_the_click(browser: Any, live: Any, answer: Any, reason: str | None) -> None:
    CASE(Prepared(browser, held_session(True, 1500)), live, *answer, reason)


@REASONS
@ANSWERS
def test_the_page_starts_late(browser: Any, live: Any, answer: Any, reason: str | None) -> None:
    CASE(Prepared(browser, held_session(False, 11000)), live, *answer, reason)


@REASONS
@ANSWERS
def test_a_late_read_that_marks_the_swarm_live_is_caught(
    browser: Any, live: Any, answer: Any, reason: str | None
) -> None:
    source = (JS / "events.js").read_text(encoding="utf-8")
    guard = "if (swarmReadError) swarmLost(swarmReadError, latest.swarm);\n  else receiveSwarm(latest.swarm);"
    assert guard in source
    planted = source.replace(guard, "receiveSwarm(latest.swarm);")
    served: list[str] = []

    def plant(context: Any) -> None:
        def answer_module(route: Any) -> None:
            served.append(route.request.url)
            route.fulfill(status=200, content_type="text/javascript; charset=utf-8", body=planted)

        context.route("**/js/events.js", answer_module)

    with pytest.raises(AssertionError, match="Last observed state shown"):
        CASE(Prepared(browser, plant), live, *answer, reason)
    assert served


@pytest.mark.parametrize("turn", range(20))
@pytest.mark.parametrize("burners", [0, 4], indirect=True)
@ANSWERS
def test_natural_runs(
    browser: Any, live: Any, answer: Any, burners: None, turn: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = parts._until

    def until(page: Any, ready: Callable[[], object]) -> None:
        started = time.perf_counter()
        try:
            real(page, ready)
        except AssertionError:
            seen = inspect.getclosurevars(ready).nonlocals
            print("MISSING", sorted(seen["others"] - seen["answered"]), "held", len(seen["held"]))
            print("RESOURCE", bool(parts.server.HUB.resource(parts.SLUG, "swarm")))
            raise
        finally:
            print(f"UNTIL {time.perf_counter() - started:.2f}s")

    monkeypatch.setattr(parts, "_until", until)
    before, started = kernel(), time.perf_counter()
    try:
        CASE(browser, live, *answer, None)
    finally:
        after = kernel()
        moved = {name: after[name] - before[name] for name in KERNEL}
        line = f"NATURAL {time.perf_counter() - started:.2f}s cpus={os.cpu_count()} {moved}"
        print(line)
        folder = Path(os.environ.get("PROOF_REPORT_DIR") or "test-results")
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"natural-{os.getpid()}.txt").open("a") as report:
            report.write(line + "\n")
