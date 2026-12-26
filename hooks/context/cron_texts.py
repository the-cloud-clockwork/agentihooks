"""Forgets which seat cron texts a session holds, on every platform: the inbox itself cannot load on Windows."""

import sys
from typing import Any

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from scripts.storage.errors import StoreError


def compacted(payload: dict[str, Any]) -> None:
    """A compaction may have dropped the texts, so the next firing of each is whole; one of a sub agent dropped none."""
    if sys.platform == "win32" or payload.get("agent_id"):
        return
    try:
        from hooks.context.inbox_delivery import forget_cron_texts

        forget_cron_texts(payload.get("session_id", ""))
    except (ImportError, OSError, StoreError) as e:
        log("seat cron text reset failed", {"error": str(e)})
