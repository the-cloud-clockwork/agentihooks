"""Memory and liveness of one shared MCP daemon with many connected sessions.

    python -m scripts.mcp_memory_probe

Starts the server of this checkout on a free port under a throwaway home, once without and once with protocol sessions,
and never touches the installed daemon. At each level every session connects before the first tool listing and stays
connected until the memory is read, and the health address is asked 1,000 times or more from the first listing until
after the last. Exit 1 when the memory is unread or not below what one server process per session took, or when the
health address misses an answer. A failed listing ends the run.
"""

from __future__ import annotations

import asyncio
import http.client
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple

from scripts import mcp_client, mcp_probe
from scripts.profiles import certify

LEVELS = mcp_probe.LEVELS
REQUESTS = mcp_probe.REQUESTS
PROCESSES, PROCESS_MB = 29, 42
BUDGET_MB = PROCESSES * PROCESS_MB
HEALTH_PATH = "/healthz"
STATELESS = {"stateless": "true", "stateful": "false"}
OWN_SETTINGS = ("AGENTIHOOKS_", "ALLOWED_TOOLS", "MCP_")


class Reading(NamedTuple):
    mode: str
    sessions: int
    requests: int
    p95_ms: float
    memory_mb: float | None
    healthy: int
    asked: int


def p95(spent: list[float]) -> float:
    return statistics.quantiles(spent, n=20, method="inclusive")[-1]


def soak(port: int, least: int, loaded: threading.Event) -> tuple[int, int]:
    """Ask the health address one request after another, at least that often and until the load ended.

    Returns how many came back 200 and how many were sent. The first request that gets no reply ends it.
    """
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=mcp_probe.TIMEOUT_S)
    healthy = asked = 0
    try:
        while asked < least or not loaded.is_set():
            asked += 1
            connection.request("GET", HEALTH_PATH)
            reply = connection.getresponse()
            reply.read()
            healthy += reply.status == 200
    except (OSError, http.client.HTTPException):
        return healthy, asked
    finally:
        connection.close()
    return healthy, asked


async def _session(port: int, name: str, requests: int, together: asyncio.Barrier) -> list[float]:
    from fastmcp.client.transports import StreamableHttpTransport

    transport = StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp", headers={mcp_probe.CALLER: name})
    spent: list[float] = []
    async with mcp_client.connect(transport, timeout=mcp_probe.TIMEOUT_S) as client:
        await together.wait()
        for _ in range(requests):
            start = time.perf_counter()
            await client.list_tools_mcp()
            spent.append((time.perf_counter() - start) * 1000)
        await together.wait()
        await together.wait()
    return spent


async def _level(mode: str, port: int, pid: int, sessions: int) -> Reading:
    together, loaded = asyncio.Barrier(sessions + 1), threading.Event()
    shares = [len(range(first, REQUESTS, sessions)) for first in range(sessions)]
    async with asyncio.TaskGroup() as group:
        held = [
            group.create_task(_session(port, f"{mode}-{sessions}-{number}", share, together))
            for number, share in enumerate(shares)
        ]
        await together.wait()
        health = asyncio.create_task(asyncio.to_thread(soak, port, REQUESTS, loaded))
        try:
            await together.wait()
        finally:
            loaded.set()
        healthy, asked = await health
        memory = mcp_probe.memory_mb(pid)
        await together.wait()
    spent = [ms for one in held for ms in one.result()]
    return Reading(mode, sessions, len(spent), p95(spent), memory, healthy, asked)


def measure() -> list[Reading]:
    kept = {name: value for name, value in os.environ.items() if not name.startswith(OWN_SETTINGS)}
    found: list[Reading] = []
    for mode, stateless in STATELESS.items():
        with tempfile.TemporaryDirectory() as home:
            own = {name: home for name in ("HOME", "AGENTIHOOKS_HOME")}
            own |= {"BROADCAST_FILE": f"{home}/broadcast.json", "MCP_STATELESS_HTTP": stateless}
            with certify.serving(kept | own, Path(home, "server.log")) as (port, pid):
                found += [asyncio.run(_level(mode, port, pid, level)) for level in LEVELS]
    return found


def faults(reading: Reading) -> list[str]:
    where = f"{reading.mode}, {reading.sessions} sessions"
    found: list[str] = []
    if reading.memory_mb is None:
        found.append(f"{where}: the memory of the server cannot be read")
    elif reading.memory_mb >= BUDGET_MB:
        found.append(f"{where}: the server holds {reading.memory_mb:.0f} MiB, not below {BUDGET_MB}")
    if reading.healthy < reading.asked:
        found.append(f"{where}: {HEALTH_PATH} answered {reading.healthy} of {reading.asked} requests")
    return found


def report(readings: list[Reading]) -> str:
    lines = [
        "| Server | Sessions | Memory | Budget | p95 of a tool listing | Listings | Health answers |",
        "|---|---|---|---|---|---|---|",
    ]
    for one in readings:
        memory = "unknown" if one.memory_mb is None else f"{one.memory_mb:.1f} MiB"
        lines.append(
            f"| {one.mode} | {one.sessions} | {memory} | {BUDGET_MB:,} MiB | {one.p95_ms:.1f} ms"
            f" | {one.requests} | {one.healthy} of {one.asked} |"
        )
    return "\n".join([*lines, *(f"FAULT: {fault}" for one in readings for fault in faults(one))])


def main() -> int:
    readings = measure()
    print(report(readings))
    return 1 if any(map(faults, readings)) else 0


if __name__ == "__main__":
    sys.exit(main())
