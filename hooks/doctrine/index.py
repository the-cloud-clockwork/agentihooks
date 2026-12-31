from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from urllib.parse import quote

from hooks.context.injection_budget import units
from hooks.doctrine.schema import DoctrineError, Document, Section

LIMIT = 2_500
DOTTED_RULE = "rule."
RULE = "rule/"
MARK = "…"
NUMBER = re.compile(r"\d+(?:\.\d+)*")
WHEN = {"trigger": "before its tool or file", "request": "on request", "role": "told below", "always": "told above"}
GROUPS = {"rule": "Rules", "shared": "Shared directives", "profile": "Profiles", "skill": "Skills"}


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


def canonical(identifier: str) -> str:
    """The one id of a rule, whether a layer writes it ``rule/x`` or ``rule.x``."""
    return RULE + identifier.removeprefix(DOTTED_RULE) if identifier.startswith(DOTTED_RULE) else identifier


def owner(identifier: str, documents: Iterable[str], declared: str = "") -> str:
    """The declared document a section id belongs to, the longest name first; "" when none holds it."""
    named = (name for name in documents if identifier.startswith(f"{name}."))
    return declared or max(named, key=len, default="")


def manifestos(documents: Mapping[str, Document]) -> dict[str, str]:
    """The file stem of each declared document that is a manifesto, by its declared name."""
    return {
        name: document.path.stem
        for name, document in documents.items()
        if document.path is not None and document.path.parent.name == "manifestos"
    }


def split(section: Section, documents: Iterable[str] = ()) -> tuple[str, str]:
    """The document a section stands in and its name there, as the server's address joins them; no name for a
    document that stands alone."""
    identifier = canonical(section.id)
    group, numbered, number = identifier.partition("#")
    if numbered:
        return short_name(group), number
    group, grouped, name = identifier.partition("/")
    if grouped:
        return group, name
    held = owner(identifier, documents, section.document)
    if held and identifier.startswith(f"{held}."):
        return held, identifier.removeprefix(f"{held}.")
    stem = identifier.rstrip("0123456789.")
    number = identifier.removeprefix(f"{stem}.")
    return (stem, number) if stem and NUMBER.fullmatch(number) else (identifier, "")


def conditions(tools: Iterable[str], paths: Iterable[str], content: Iterable[str]) -> str:
    """The exact tools, paths and content a section is told before."""
    return "; ".join([*tools, *(f"path {glob}" for glob in paths), *(f"content {pattern}" for pattern in content)])


def _title(document: str, section: Section, titles: Mapping[str, str]) -> str:
    stem, numbered, _ = section.id.partition("#")
    words = stem.replace("-", " ").split() if numbered else ()
    named = " ".join(word if len(word) < 3 else word.capitalize() for word in words)
    return " ".join((titles.get(document) or GROUPS.get(document) or named or document).split())


def _place(name: str) -> tuple[bool, tuple[int, ...], str]:
    numbers = tuple(map(int, name.split("."))) if NUMBER.fullmatch(name) else ()
    return bool(numbers), numbers, name


def _row(document: str, title: str, held: Mapping[str, Section]) -> str:
    moments = [
        f"{when}: {' '.join(sorted(names, key=_place))}"
        for level, when in WHEN.items()
        if (names := [name for name, section in held.items() if section.level == level])
    ]
    return f"{document} — {title} — {'; '.join(moments)} → {address(document)}/{MARK}"


def build(sections: Sequence[Section], documents: Mapping[str, Document] | None = None) -> str:
    """One row for each document: its id, title, the moment each of its sections is told and the address, where a
    section's name takes the place of the mark."""
    declared = documents or {}
    titles = {name: document.title for name, document in declared.items()}
    rows: dict[str, dict[str, Section]] = {}
    for item in sections:
        document, name = split(item, declared)
        rows.setdefault(document, {})[name] = item
    lines: list[str] = []
    for document, held in rows.items():
        if alone := held.pop("", None):
            title = " ".join((alone.title or alone.heading or document).split())
            lines.append(f"{document} — {title} — {WHEN[alone.level]} → {address(document)}")
        if held:
            lines.append(_row(document, _title(document, next(iter(held.values())), titles), held))
    text = "\n".join(lines)
    if (actual := units(text)) > LIMIT:
        raise DoctrineError(f"index budget exceeded: {actual} > {LIMIT}; curate titles and conditions")
    return text
