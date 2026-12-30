from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from scripts.swarm.health.findings import Finding

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient


def findings(redis: StoreClient, slug: str, now_ms: int) -> list[Finding]:
    raw = redis.get("swarm:pane-watch")
    if not raw:
        return []
    try:
        saved = json.loads(raw)
        if now_ms / 1000 - saved["at"] > 300:
            return []
        found: list[Finding] = []
        for item in saved["findings"]:
            rows: list[dict[str, Any]] = [row for row in item.get("rows", []) if row.get("slug") in ("", slug)]
            if not rows:
                continue
            found.append(
                Finding(
                    item["kind"],
                    "operator",
                    item["summary"],
                    tuple(item["evidence"]),
                    item["threshold"],
                    measure=len(rows),
                    rows=tuple(rows),
                    rows_total=len(rows),
                    last_outcome="observed",
                )
            )
        return found
    except (ValueError, KeyError, TypeError):
        return []
