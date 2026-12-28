"""Load probe of the running MCP daemon: does it answer every request, and how much memory does it hold after.

    agentihooks mcp probe

Each level opens its connections at once and shares 1,000 requests among them. Every connection names its own caller, so
the rate limit of one caller is never what the probe measures. Exit 1 on an unanswered request, on memory over the limit
or on a server whose memory cannot be read.
"""

from __future__ import annotations

import http.client
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from scripts import local_secret, port_owner

LEVELS = (10, 30)
REQUESTS = 1_000
MEMORY_LIMIT_MB = 256.0
TIMEOUT_S = 30.0
CALLER = "x-agentihooks-agent-name"
BODY = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
ACCEPT = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


class Target(NamedTuple):
    host: str
    port: int
    path: str
    pid: int | None


class Reading(NamedTuple):
    connections: int
    requests: int
    failed: int
    median_ms: float
    slowest_ms: float
    memory_mb: float | None


def memory_mb(pid: int | None) -> float | None:
    """The resident memory of a process, None where it cannot be read."""
    try:
        status = Path("/proc", str(pid), "status").read_text()
    except OSError:
        return None
    line = next((line for line in status.splitlines() if line.startswith("VmRSS:")), "")
    return int(line.split()[1]) / 1024 if line else None


def _answered(connection: http.client.HTTPConnection, path: str, headers: dict[str, str]) -> bool:
    try:
        connection.request("POST", path, BODY, headers)
        reply = connection.getresponse()
        return b'"tools"' in reply.read() and reply.status == 200
    except (OSError, http.client.HTTPException):
        connection.close()
        return False


def _caller(target: Target, headers: dict[str, str], requests: int) -> list[tuple[bool, float]]:
    connection = http.client.HTTPConnection(target.host, target.port, timeout=TIMEOUT_S)
    seen: list[tuple[bool, float]] = []
    try:
        for _ in range(requests):
            start = time.perf_counter()
            seen.append((_answered(connection, target.path, headers), (time.perf_counter() - start) * 1000))
    finally:
        connection.close()
    return seen


def probe(target: Target, connections: int, requests: int = REQUESTS) -> Reading:
    """Send the requests over that many connections at once."""
    shares = [len(range(first, requests, connections)) for first in range(connections)]
    sent = {**ACCEPT, **local_secret.carried(target.port)}
    headers = [{**sent, CALLER: f"probe-{connections}-{number}"} for number in range(connections)]
    with ThreadPoolExecutor(connections) as pool:
        answers = [one for seen in pool.map(_caller, [target] * connections, headers, shares) for one in seen]
    spent = [ms for _, ms in answers]
    failed = sum(not answered for answered, _ in answers)
    return Reading(connections, requests, failed, statistics.median(spent), max(spent), memory_mb(target.pid))


def faults(reading: Reading, limit_mb: float = MEMORY_LIMIT_MB) -> list[str]:
    where = f"{reading.connections} connections"
    found: list[str] = []
    if reading.failed:
        found.append(f"{where}: {reading.failed} of {reading.requests} requests went unanswered")
    if reading.memory_mb is None:
        found.append(f"{where}: the memory of the server cannot be read")
    elif reading.memory_mb > limit_mb:
        found.append(f"{where}: the server holds {reading.memory_mb:.0f} MB, over {limit_mb:.0f}")
    return found


def main(target: Target, limit_mb: float = MEMORY_LIMIT_MB) -> int:
    found: list[str] = []
    for connections in LEVELS:
        try:
            reading = probe(target, connections)
        except port_owner.Taken as held:
            print(f"FAULT: {held}")
            return 1
        memory = "unknown" if reading.memory_mb is None else f"{reading.memory_mb:.0f} MB"
        print(
            f"{connections:>3} connections {reading.requests:>5} requests {reading.failed:>4} failed"
            f" {reading.median_ms:>7.1f} ms median {reading.slowest_ms:>8.1f} ms slowest {memory} memory"
        )
        found += faults(reading, limit_mb)
    for fault in found:
        print(f"FAULT: {fault}")
    return 1 if found else 0
