"""Throwaway: what an unanswered request of the probe test met, removed again before the landing."""

from __future__ import annotations

import http.client
import itertools
import multiprocessing
import os
import platform
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from scripts import mcp_probe
from tests.test_mcp_probe import Handler, Server, _target

pytestmark = [pytest.mark.unit]
SECONDS = 10
NAMES = (
    "ListenOverflows",
    "ListenDrops",
    "TCPReqQFullDoCookies",
    "TCPReqQFullDrop",
    "SyncookiesSent",
    "SyncookiesFailed",
    "TCPTimeouts",
)


def _burn(until: float) -> None:
    while time.time() < until:
        pass


def _kernel() -> dict[str, int]:
    lines = [line.split() for line in Path("/proc/net/netstat").read_text().splitlines() if line.startswith("TcpExt:")]
    found = dict(zip(lines[0][1:], map(int, lines[1][1:]), strict=True)) if len(lines) == 2 else {}
    return {name: found.get(name, -1) for name in NAMES}


@pytest.mark.parametrize("burners", [0, 4])
@pytest.mark.parametrize("backlog", [5, 128])
def test_what_the_first_try_met(backlog: int, burners: int, monkeypatch: pytest.MonkeyPatch) -> None:
    met: Counter[str] = Counter()

    def answered(connection: http.client.HTTPConnection, path: str, caller: str) -> bool:
        new, start, step = connection.sock is None, time.perf_counter(), "request"
        try:
            connection.request("POST", path, mcp_probe.BODY, {**mcp_probe.ACCEPT, mcp_probe.CALLER: caller})
            step = "response"
            reply = connection.getresponse()
            return b'"tools"' in reply.read() and reply.status == 200
        except (OSError, http.client.HTTPException) as error:
            spent = time.perf_counter() - start
            met[f"{caller.rsplit('-', 1)[0]} new={new} {step} {type(error).__name__} {error} {spent:.1f}s"] += 1
            connection.close()
            return False

    monkeypatch.setattr(mcp_probe, "_answered", answered)
    monkeypatch.setattr(Server, "request_queue_size", backlog)
    made = Server(("127.0.0.1", 0), Handler)
    made.count, made.callers = itertools.count(1), Counter()
    threading.Thread(target=made.serve_forever, daemon=True).start()
    until, lines, rounds, slow = time.time() + SECONDS, [], 0, 0
    spawn = multiprocessing.get_context("spawn")
    busy = [spawn.Process(target=_burn, args=(until,), daemon=True) for _ in range(burners)]
    for one in busy:
        one.start()
    before = _kernel()
    try:
        while time.time() < until:
            rounds += 1
            for level in mcp_probe.LEVELS:
                reading = mcp_probe.probe(_target(made), level, 4 * level)
                slow += reading.slowest_ms > 900
                if reading.failed:
                    lines.append(f"round {rounds} level {level} failed {reading.failed} {reading.slowest_ms:.0f} ms")
    finally:
        for one in busy:
            one.join()
        made.shutdown()
        made.server_close()
    after = _kernel()
    pytest.fail(
        f"backlog {backlog} burners {burners} cpus {os.cpu_count()} kernel {platform.release()} rounds {rounds}"
        f" slow levels {slow} failed levels {len(lines)}\n"
        + "\n".join(f"{count} x {what}" for what, count in met.items())
        + f"\ncounters { ({name: after[name] - before[name] for name in NAMES}) }\n"
        + "\n".join(lines[:10]),
        pytrace=False,
    )
