"""Live check that each guard the package ships was judged before its first last day: renewed past it, or its row says
why it ended."""

import json
from typing import Any

FIRST_END = 1_798_675_200_000


def unanswered() -> list[str]:
    from hooks.context import conditions
    from scripts import ttl

    rows: dict[str, dict[str, Any]] = json.loads(conditions.PACKAGE_ENDS_FILE.read_text())["conditions"]
    return sorted(name for name, row in rows.items() if not row.get("ended") and ttl.standing_end(row) <= FIRST_END)


def answered() -> bool:
    return not unanswered()
