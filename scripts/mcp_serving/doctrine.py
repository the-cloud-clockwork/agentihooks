from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote

from hooks.doctrine import slicer
from hooks.mcp._library import HOMES_KEPT, LIBRARY, Home, etag
from scripts.profiles import doctrine as store
from scripts.profiles.sidecar import DoctrineError
from scripts.updater import installed_version

TEMPLATE = "doctrine://{doc}/{section}{?format,depth}"
INDEX = "doctrine://index"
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

    def row(self) -> dict[str, str]:
        return {key: getattr(self, key) for key in ("id", "title", "disclosure", "digest", "uri")}


def identifier(value: str) -> str:
    decoded = unquote(value)
    if decoded.startswith(("/", "\\")) or "\\" in decoded or any(part in (".", "..") for part in decoded.split("/")):
        raise ValueError("unsafe doctrine identifier")
    if "%" in decoded or "\x00" in decoded:
        raise ValueError("unsafe doctrine identifier")
    return decoded


def short_name(group: str) -> str:
    return group.casefold().removesuffix("-manifesto")


def entries(home: Home) -> tuple[Entry, ...]:
    return catalogue(home.root, repr((home.index, home.files)))


@lru_cache(maxsize=HOMES_KEPT)
def catalogue(root: Path, _revision: str) -> tuple[Entry, ...]:
    home = LIBRARY.home(root)
    from hooks.mcp._library import texts as home_texts

    texts = home_texts(root)
    found: dict[str, Entry] = {}
    for document in home.documents.values():
        prefix = short_name(document.group)
        text = texts[document.id]
        title = next((line.lstrip("# ") for line in text.splitlines() if line.startswith("#")), document.description)
        _, numbered, number = document.id.partition("#")
        key = f"{prefix}.{number}" if numbered else document.id
        address = f"{prefix}/{number}" if numbered else document.id
        parts = slicer.sections(text) if numbered else []
        found[key] = Entry(
            key,
            document.id,
            number if any(part.number == number for part in parts) else "",
            title,
            document.place,
            document.digest or title,
            "doctrine://" + quote(address, safe="/"),
            document.roles,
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
            )
        if numbered and (whole := _group(home, document.group)):
            uri = "doctrine://manifesto/" + quote(prefix, safe="")
            found.setdefault(prefix, replace(whole, id=prefix, uri=uri))
    return tuple(found.values())


def _group(home: Home, name: str) -> Entry | None:
    parts = [document for document in home.documents.values() if document.group == name]
    if not parts:
        return None
    roles = tuple(sorted({role for part in parts for role in part.roles}))
    return Entry(name, name, "", name, parts[0].place, name, "doctrine://docs/" + quote(name, safe="/"), roles)


def resolve(home: Home, id: str) -> Entry:
    wanted = identifier(id)
    rows = entries(home)
    found = next((row for row in rows if row.id == wanted or row.source == wanted), None) or _group(home, wanted)
    if found is not None:
        return found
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
    return next((row.id for row in entries(home) if row.uri == uri), "")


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
    LIBRARY.refresh()
