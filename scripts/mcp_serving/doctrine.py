from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote

from hooks.doctrine import slicer
from hooks.doctrine.index import DOTTED_RULE, RULE, canonical, conditions, served, short_name
from hooks.mcp._library import HOMES_KEPT, LIBRARY, Home, etag
from scripts.profiles import doctrine as store
from scripts.profiles.sidecar import DoctrineError
from scripts.updater import installed_version

TEMPLATE = "doctrine://{doc}/{section}{?format,depth}"
ADDRESS = "doctrine://"
INDEX = "doctrine://index"
SECTION = re.compile(r"([^/#]+)/(\d+(?:\.\d+)*|preamble)")
FORMATS = ("md", "json", "digest")


@dataclass(frozen=True)
class Entry:
    id: str
    source: str
    section: str
    title: str
    disclosure: str
    digest: str
    uri: str
    roles: tuple[str, ...] = ()
    when: str = ""

    def row(self) -> dict[str, str]:
        return {key: getattr(self, key) for key in ("id", "title", "disclosure", "when", "digest", "uri")}


def identifier(value: str) -> str:
    decoded = unquote(value)
    if decoded.startswith(("/", "\\")) or "\\" in decoded or any(part in (".", "..") for part in decoded.split("/")):
        raise ValueError("unsafe doctrine identifier")
    if "%" in decoded or "\x00" in decoded:
        raise ValueError("unsafe doctrine identifier")
    return decoded


def entries(home: Home) -> tuple[Entry, ...]:
    return catalogue(home.root, repr((home.index, home.files)))


def _spelled(wanted: str) -> tuple[str, ...]:
    """The id, and the other way a rule or a section of a manifesto file is written."""
    if wanted.startswith(DOTTED_RULE):
        return wanted, canonical(wanted)
    if wanted.startswith(RULE):
        return wanted, DOTTED_RULE + wanted.removeprefix(RULE)
    group, numbered, _ = wanted.partition("#")
    return (wanted, served(group, wanted)[0]) if numbered else (wanted,)


def _told(home: Home, texts: Mapping[str, str]) -> dict[str, str]:
    """The exact tools, paths and content each document is told before, by its one id; a rule no layer declares any
    for has the paths of its file."""
    found: dict[str, str] = {}
    for key, document in sorted(home.documents.items(), key=lambda item: item[0].startswith(DOTTED_RULE)):
        if when := conditions(document.triggers, document.paths, document.content):
            found[canonical(key)] = when
    for key in home.documents:
        if key.startswith(RULE) and key not in found:
            found[key] = conditions((), store.rule_paths(texts[key]), ())
    return found


@lru_cache(maxsize=HOMES_KEPT)
def catalogue(root: Path, _revision: str) -> tuple[Entry, ...]:
    home = LIBRARY.home(root)
    from hooks.mcp._library import texts as home_texts

    texts = home_texts(root)
    found: dict[str, Entry] = {}
    told = _told(home, texts)
    for document in home.documents.values():
        prefix = short_name(document.group)
        text = texts[document.id]
        headings = [line.lstrip("# ") for line in text.splitlines() if line.startswith("#")]
        title = document.description if document.description in headings else next(iter(headings), document.description)
        when = told.get(canonical(document.id), "")
        _, numbered, number = document.id.partition("#")
        key, address = served(document.group, document.id)
        parts = slicer.sections(text) if numbered else []
        found[key] = Entry(
            key,
            document.id,
            number if any(part.number == number for part in parts) else "",
            title,
            document.place,
            document.digest or title,
            address,
            document.roles,
            when,
        )
        for part in parts:
            section_id = f"{prefix}.{part.number}"
            found[section_id] = Entry(
                section_id,
                document.id,
                part.number,
                part.title,
                document.place,
                document.digest or part.title,
                "doctrine://" + quote(f"{prefix}/{part.number}", safe="/"),
                document.roles,
                when if part.number == number else "",
            )
        if numbered and (whole := _group(home, document.group)):
            uri = "doctrine://manifesto/" + quote(prefix, safe="")
            found.setdefault(prefix, replace(whole, id=prefix, uri=uri))
    for key in [key for key in found if key.startswith(DOTTED_RULE)]:
        name = canonical(key)
        found.setdefault(name, replace(found[key], id=name, uri=ADDRESS + quote(name, safe="/")))
    return tuple(found.values())


def _group(home: Home, name: str) -> Entry | None:
    parts = [document for document in home.documents.values() if document.group == name]
    if not parts:
        return None
    roles = tuple(sorted({role for part in parts for role in part.roles}))
    return Entry(name, name, "", name, parts[0].place, name, "doctrine://docs/" + quote(name, safe="/"), roles)


def resolve(home: Home, id: str) -> Entry:
    wanted = identifier(id).strip().removeprefix(ADDRESS)
    rows = entries(home)
    for name in _spelled(wanted):
        for row in rows:
            if name in (row.id, row.source, unquote(row.uri).removeprefix(ADDRESS), "docs/" + row.source):
                return row
    if whole := _group(home, wanted):
        return whole
    if section := SECTION.fullmatch(wanted):
        wanted = f"{section[1]}#{section[2]}"
    record = store.record(home.root)
    known = {value for row in rows for value in (row.source, row.id)}
    selected = store.resolve(
        wanted, known, home.source_aliases if home.source_aliases is not None else store.aliases_of(record)
    )
    return next(row for row in rows if selected in (row.id, row.source))


def render(home: Home, id: str, format: str = "md", depth: int = 1) -> tuple[str, str, dict[str, str]]:
    if format not in FORMATS:
        raise ValueError("format must be md, json or digest")
    if depth < 0:
        raise ValueError("depth must be nonnegative")
    row = resolve(home, id)
    from hooks.mcp._library import read

    text = read(home.root, row.source.partition("#")[0] if row.section else row.source)
    if row.section:
        try:
            text = slicer.slice(text, row.section, depth)
        except KeyError as exc:
            raise DoctrineError(f"{row.id} is no longer in its document; call doctrine_reload") from exc
    metadata = {
        "doctrine/etag": etag(text),
        "doctrine/disclosure": row.disclosure,
        "doctrine/version": installed_version(),
    }
    if format == "json":
        return (
            json.dumps({**row.row(), "text": text, "depth": depth, "_meta": metadata}, ensure_ascii=False),
            "application/json",
            metadata,
        )
    if format == "digest":
        return row.digest, "text/plain", metadata
    return text, "text/markdown", metadata


def resource_id(home: Home, uri: str) -> str:
    if found := next((row.id for row in entries(home) if row.uri == uri), ""):
        return found
    try:
        return resolve(home, uri).id
    except ValueError:
        return ""


def lookup(home: Home, query: str, limit: int) -> list[dict[str, str | float]]:
    from hooks.doctrine.schema import Doctrine, Section
    from hooks.doctrine.search import scored
    from scripts.profiles import doctrine_check

    if home.source_texts is None:
        ranked = doctrine_check.scored(home.root, query, limit)
    else:
        sections = {
            key: Section(
                document.digest,
                (),
                (),
                {},
                id=key,
                title=f"{key} {document.description} " * doctrine_check.TITLE_WEIGHT,
                text=home.source_texts[key],
            )
            for key, document in home.documents.items()
        }
        ranked = [
            (key, home.documents[key].description, score)
            for key, _, score in scored(Doctrine(sections=sections), query, (), max(limit, 1))
        ]
    return [
        {**resolve(home, id).row(), "id": id, "description": description, "score": round(score, 4)}
        for id, description, score in ranked
    ]


def invalidate() -> None:
    catalogue.cache_clear()
    LIBRARY.reread()
