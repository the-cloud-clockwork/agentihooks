"""The one automatic compaction limit of every installed session, written into the native settings of its harness."""

from typing import Any

from hooks import config

RESERVE = 33_000


def apply(doc: dict[str, Any], target: str) -> dict[str, Any]:
    tokens = config.AUTO_COMPACT_AT * 1000
    if target == "claude":
        window = tokens + RESERVE
        doc["autoCompactWindow"] = window
        doc["idleCompaction"] = False
        doc["env"] = {
            **doc.get("env", {}),
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window),
            "DISABLE_AUTO_COMPACT": "0",
        }
    elif target == "codex":
        doc["model_auto_compact_token_limit"] = tokens
    return doc
