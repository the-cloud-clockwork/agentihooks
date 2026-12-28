from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote

from hooks.context.injection_budget import units
from hooks.doctrine.schema import DoctrineError, Section

LIMIT = 2_500


def address(identifier: str) -> str:
    return f"doctrine://{quote(identifier, safe='/#:.')}"


def _when(section: Section) -> str:
    if section.level == "role":
        return f"role {', '.join(section.roles)}" if section.roles else "role"
    if section.level == "request":
        return "on request"
    conditions = list(section.triggers)
    conditions.extend(f"path {pattern}" for pattern in section.paths)
    conditions.extend(f"content {pattern}" for pattern in section.content)
    return "; ".join(conditions) or "before tool use"


def build(sections: Sequence[Section]) -> str:
    rows = [
        f"{item.id} — {' '.join((item.title or item.heading or item.id).split())} — "
        f"{' '.join(_when(item).split())} → {address(item.id)}"
        for item in sections
        if item.level in ("role", "trigger", "request")
    ]
    text = "\n".join(rows)
    if (actual := units(text)) > LIMIT:
        raise DoctrineError(f"index budget exceeded: {actual} > {LIMIT}; curate titles and conditions")
    return text
