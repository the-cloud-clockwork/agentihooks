"""The memory and liveness limits of the shared MCP daemon, measured on the real server.

The measurement takes over a minute, so the suite does not collect this file. Run it by name:

    gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests=tests/mcp_memory_topology_probe.py
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts import mcp_memory_probe

pytestmark = [pytest.mark.timeout(240), pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture(scope="module")
def real() -> list[mcp_memory_probe.Reading]:
    readings = mcp_memory_probe.measure()
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(folder, "mcp-memory-topology.md").write_text(mcp_memory_probe.report(readings) + "\n")
    return readings


def test_the_real_daemon_stays_below_the_budget_with_10_and_with_30_sessions(
    real: list[mcp_memory_probe.Reading],
) -> None:
    assert [(one.mode, one.sessions, one.requests) for one in real] == [
        (mode, sessions, 1_000) for mode in ("stateless", "stateful") for sessions in (10, 30)
    ]
    assert all(one.memory_mb and one.memory_mb < mcp_memory_probe.BUDGET_MB and one.p95_ms > 0 for one in real)


def test_the_real_daemon_answers_every_health_request_of_the_soak(real: list[mcp_memory_probe.Reading]) -> None:
    assert all(one.healthy == one.asked >= 1_000 for one in real), real
