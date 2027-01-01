from typing import Any

TABLE = "tui"
KEY = "status_line"
LABEL = f"{TABLE}.{KEY}"


def apply(doc: dict[str, Any], base: dict[str, Any], target: str) -> dict[str, Any]:
    """Return *doc* with the Codex status line of the *base* settings, whatever a later layer named."""
    line = base.get(TABLE, {}).get(KEY)
    if target != "codex" or line is None:
        return doc
    return {**doc, TABLE: {**doc.get(TABLE, {}), KEY: line}}
