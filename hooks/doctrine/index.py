from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote

from hooks.context.injection_budget import units
from hooks.doctrine.schema import DoctrineError, Section

LIMIT = 2_500


def address(identifier: str) -> str:
    return f"doctrine://{quote(identifier, safe='/#:.')}"


def short_name(group: str) -> str:
    return group.casefold().removesuffix("-manifesto")


def served(group: str, document: str) -> tuple[str, str]:
    """The id and the address the MCP server gives a document a home stores under *document*."""
    _, numbered, number = document.partition("#")
    if not numbered:
        return document, f"doctrine://{quote(document, safe='/')}"
    prefix = short_name(group)
    return f"{prefix}.{number}", f"doctrine://{quote(f'{prefix}/{number}', safe='/')}"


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
