"""Live check that the age of a tool server under systemd counts from the newer of the unit's stamp and its own record,
asked of the installed code over made up stamps."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

UP_S = 50_000.0
NEW_S, OLD_S, AHEAD_S = 100, 10_000, -5_000
NEAR_S = 60


def _newer(unit_s: int, record_s: int) -> bool:
    """Whether a server whose unit and record started that many seconds ago reads as the newer start."""
    from scripts import mcp_daemon

    record = (datetime.now(UTC) - timedelta(seconds=record_s)).strftime("%Y-%m-%dT%H:%M:%S%z")
    with (
        patch.object(mcp_daemon, "time", SimpleNamespace(monotonic=lambda: UP_S)),
        patch.object(mcp_daemon, "_unit_property", return_value=str(int((UP_S - unit_s) * 1_000_000))),
        patch.object(mcp_daemon, "read_pidfile", return_value={"started_at": record}),
    ):
        age = cast(Any, mcp_daemon)._start_age("systemd")
    return age is not None and abs(age - NEW_S) < NEAR_S


def newer() -> bool:
    """Whether the newer start counts on either side, and a stamp ahead of the clock on either side does not."""
    return all(_newer(*ages) for ages in ((NEW_S, OLD_S), (OLD_S, NEW_S), (NEW_S, AHEAD_S), (AHEAD_S, NEW_S)))
