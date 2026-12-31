from typing import Any

from hooks import config

RESERVE = 33_000


def apply(doc: dict[str, Any], target: str) -> dict[str, Any]:
    tokens = config.AUTO_COMPACT_AT * 1000
    if target == "claude":
        window = tokens + RESERVE
        env = {**doc.get("env", {}), "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window), "DISABLE_AUTO_COMPACT": "0"}
        return {**doc, "autoCompactWindow": window, "idleCompaction": False, "env": env}
    if target == "codex":
        rest = {key: value for key, value in doc.items() if key != "model_auto_compact_token_limit"}
        return {"model_auto_compact_token_limit": tokens, **rest}
    return doc
