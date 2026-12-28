"""Live check that each guard the package ships was judged before its first last day: renewed past it, or its row says
why it ended."""

import json
from typing import Any


def unanswered() -> list[str]:
    from hooks.context import conditions
    from scripts import ttl

    rows: dict[str, dict[str, Any]] = json.loads(conditions.PACKAGE_ENDS_FILE.read_text())["conditions"]
    first_end = ttl.standing_end({})
    return sorted(name for name, row in rows.items() if not row.get("ended") and ttl.standing_end(row) <= first_end)


def answered() -> bool:
    return not unanswered()
