"""Live check that a hive's masters member shows inside its hive, asked of the installed status, finding and metric
readers over one planted hive held in memory."""

import time
from typing import Any
from unittest.mock import MagicMock, patch

HIVE, PART = "main", "part"
NAME, CODE = "hive-ab23", "hive-cd45"


def gauged() -> bool:
    """Whether a masters member's login carries the name of its hive, and the gauge reader adds its agents to it."""
    from scripts.hive import auth, otel_presence

    login = auth.env_text("https://hive.example", {"id": PART, "ledger_credential": "probe", "part_of": NAME})
    text = "".join(
        f'{otel_presence.HIVE}{{{labels}}} 1\n{otel_presence.HIVE_AGENTS}{{harness="claude",{labels}}} 2\n'
        for labels in (
            f'hive_id="{HIVE}",hive_name="{NAME}"',
            f'hive_id="{PART}",hive_name="{NAME}",{otel_presence.PART}="{NAME}"',
        )
    )
    shown = [(hive["id"], hive["agents"]) for hive in otel_presence.hives(text, 1)]
    return f"{auth.PART_OF_ENV}={NAME}\n" in login and shown == [(HIVE, {"claude": 4})]


def folded() -> bool:
    """Whether the planted hive has one status entry with its own room, one metric row, one finding that names its
    quiet masters member inside it, and one hive in the live gauges."""
    from scripts.hive import auth, hive_state, registry
    from scripts.swarm import metrics_service, status
    from scripts.swarm.health import quiet_hives

    now_ms = int(time.time() * 1000)
    quiet_at = now_ms - 2 * registry.QUIET_MS
    planted: list[dict[str, Any]] = [
        {"id": HIVE, "name": NAME, "heartbeat_at": now_ms, "room": 3},
        {"id": PART, "name": CODE, "heartbeat_at": quiet_at, "room": 2},
    ]
    store: Any = MagicMock()
    with (
        patch.object(registry, "hives", return_value=planted),
        patch.object(hive_state, "index", return_value=[HIVE, PART]),
        patch.object(auth, "parts", return_value={PART: HIVE}),
        patch.object(status, "readable_hives", return_value=(planted, {})),
    ):
        entries, _ = status.shown_hives(store)
        rows = metrics_service.hive_rows(store, "probe", now_ms)
        found = quiet_hives.findings(store.redis, now_ms)
    return (
        [(entry["id"], entry["room"]) for entry in entries] == [(HIVE, 3)]
        and [row["hive"] for row in rows] == [HIVE]
        and [finding.subject for finding in found] == [f"{HIVE}/{PART}"]
        and all(CODE in finding.summary and NAME in finding.summary for finding in found)
        and gauged()
    )
