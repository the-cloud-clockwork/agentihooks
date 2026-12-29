"""The caller's documents, template assets, skills and prompts as MCP components.

Every address is looked up in the record of the caller's own home; no path is built from a request.
"""

from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import mcp.types as mt
from fastmcp.exceptions import PromptError, ResourceError
from fastmcp.prompts import Prompt
from fastmcp.resources import Resource, ResourceContent, ResourceResult
from fastmcp.server.providers import Provider
from fastmcp.skills import SkillManifest
from fastmcp.skills.provider import SkillFileResource, SkillManifestProvider
from pydantic import AnyUrl, Field

from hooks.mcp._library import Document, Home, caller_home, etag
from hooks.mcp._tags import DOCTRINE, ROLE
from hooks.mcp._tags import TEMPLATE as TEMPLATE_FILE
from hooks.mcp.doctrine import NETWORK
from scripts.mcp_serving.limits import RESPONSE_LIMIT
from scripts.profiles import doctrine
from scripts.profiles.sidecar import DoctrineError

DOCUMENTS = "doctrine://docs/"
ASSETS = "doctrine://assets/"
TEMPLATE = DOCUMENTS + "{id*}{?offset,limit,etag}"
MARKDOWN = "text/markdown"
PROMPT_LIMIT = 60_000
META = "agentihooks/"


@dataclass(frozen=True)
class Composition:
    name: str
    description: str
    lead: str
    main: str
    related: tuple[str, ...]


COMPOSITIONS = (
    Composition(
        "release",
        "How a finished change reaches the integration branch and a release, with its templates.",
        "Bring this change to the integration branch and tell what still stands before its release.",
        "rule/delivery-tiers",
        ("CI-MANIFESTO#3", "CI-MANIFESTO#7.5", "CI-MANIFESTO#12"),
    ),
    Composition(
        "audit",
        "Check a change against the gates and the rules on shape, size and types.",
        "Check the change against each rule below. Name the rule, the file and line, and the evidence for every fault.",
        "DEVELOPMENT-MANIFESTO#6",
        ("DEVELOPMENT-MANIFESTO#1", "DEVELOPMENT-MANIFESTO#2", "DEVELOPMENT-MANIFESTO#3", "DEVELOPMENT-MANIFESTO#4"),
    ),
    Composition(
        "handoff",
        "Write the handoff document a successor can continue from, with its template.",
        "Write the handoff of the work in this session.",
        "skill/handoff",
        ("CI-MANIFESTO#12",),
    ),
    Composition(
        "swarm",
        "Turn an agreed plan into a swarm ledger, with the content template.",
        "Turn the agreed plan into the content of a swarm ledger.",
        "skill/swarm-ledger",
        ("skill/init-swarm", "skill/swarm-maker", "rule/planners-first"),
    ),
)


def document_uri(doc_id: str) -> str:
    return DOCUMENTS + quote(doc_id, safe="/")


def asset_uri(key: str) -> str:
    return ASSETS + quote(key, safe="/")


def _piece(text: str, mime_type: str, offset: int = 0, limit: int = RESPONSE_LIMIT) -> ResourceResult:
    """The asked part of a text; a part that stops early says where to read on."""
    start = max(offset, 0)
    end = min(start + min(max(limit, 1), RESPONSE_LIMIT), len(text))
    meta: dict[str, Any] = {META + "etag": etag(text), META + "size": len(text)}
    part = text[start:end]
    if end < len(text):
        meta[META + "next-offset"] = end
        part += f"\n\n[cut at character {end} of {len(text)}: read on with offset={end}]"
    return ResourceResult([ResourceContent(part, mime_type=mime_type, meta=meta)])


async def _home() -> Home:
    home = await caller_home()
    if home is None:
        raise ResourceError(NETWORK)
    return home


async def read_document(
    id: Annotated[str, Field(description="A document id, a group such as a manifesto, or a citation")],
    offset: Annotated[int, Field(description="The first character to return")] = 0,
    limit: Annotated[int, Field(description="The most characters to return")] = RESPONSE_LIMIT,
    etag: Annotated[str, Field(description="The etag you hold: an unchanged document then comes back empty")] = "",
) -> ResourceResult:
    """One document of the calling session's profile home, whole or in part."""
    try:
        text = await asyncio.to_thread(doctrine.read, (await _home()).root, id)
    except DoctrineError as exc:
        raise ResourceError(str(exc)) from exc
    whole = _piece(text, MARKDOWN, offset, limit)
    meta = whole.contents[0].meta or {}
    if etag and etag == meta[META + "etag"]:
        return ResourceResult([ResourceContent("", mime_type=MARKDOWN, meta={**meta, META + "not-modified": True})])
    return whole


class DocumentResource(Resource):
    """One document under its own address."""

    document: str = Field(exclude=True)

    async def read(self) -> ResourceResult:
        return await read_document(self.document)


class AssetResource(Resource):
    """One template a document ships."""

    file: Path = Field(exclude=True)

    async def read(self) -> ResourceResult:
        return _piece(await asyncio.to_thread(self.file.read_text), self.mime_type)


def _document_resource(document: Document, role: str) -> DocumentResource:
    """A document for the home that holds it: a role tag must not hide what a home without that role was given."""
    roles = document.roles if role in document.roles else ()
    meta: dict[str, Any] = {
        META + "etag": document.etag,
        META + "size": document.size,
        META + "place": document.place,
        META + "group": document.group,
    }
    if document.digest:
        meta[META + "digest"] = document.digest
    if document.triggers:
        meta[META + "triggers"] = list(document.triggers)
    return DocumentResource(
        uri=AnyUrl(document_uri(document.id)),
        name=document.id,
        description=document.description,
        mime_type=MARKDOWN,
        meta=meta,
        tags={DOCTRINE, *(ROLE + name for name in roles)},
        document=document.id,
    )


def _asset_resource(key: str, file: Path) -> AssetResource:
    return AssetResource(
        uri=AnyUrl(asset_uri(key)),
        name=key,
        description="A template to fill in",
        mime_type=mimetypes.guess_type(file.name)[0] or "text/plain",
        tags={TEMPLATE_FILE},
        file=file,
    )


async def _composed(composition: Composition, request: str) -> str:
    home = await caller_home()
    if home is None:
        raise PromptError(NETWORK)
    text = await asyncio.to_thread(doctrine.read, home.root, composition.main)
    main = str(_piece(text.strip(), MARKDOWN, limit=PROMPT_LIMIT).contents[0].content)
    lines = [composition.lead, *([f"Asked for: {request}"] if request else []), "", main, ""]
    related = [home.documents[key] for key in composition.related if key in home.documents]
    if related:
        lines += ["Read when the step needs it, with doctrine_read(id) or resource_read(uri):"]
        lines += [f"- {found.id}: {found.digest or found.description} ({document_uri(found.id)})" for found in related]
    sources = (composition.main, *composition.related)
    assets = [key for key in home.assets if any(key.startswith(f"{source}/") for source in sources)]
    if assets:
        lines += ["Templates to fill in, read with resource_read(uri):", *(f"- {asset_uri(key)}" for key in assets)]
    return "\n".join(lines)


def _prompt(composition: Composition) -> Prompt:
    async def compose(
        request: Annotated[str, Field(description="What this is about, in one or two sentences")] = "",
    ) -> str:
        return await _composed(composition, request)

    return Prompt.from_function(compose, name=composition.name, description=composition.description)


class DoctrineProvider(Provider):
    """The documents, template assets and prompts of the calling session's home."""

    async def _list_resources(self) -> Sequence[Resource]:
        home = await caller_home()
        if home is None:
            return await super()._list_resources()
        documents = [_document_resource(document, home.role) for document in home.documents.values()]
        return [*documents, *(_asset_resource(key, file) for key, file in home.assets.items())]

    async def _list_prompts(self) -> Sequence[Prompt]:
        home = await caller_home()
        if home is None:
            return await super()._list_prompts()
        return [_prompt(composition) for composition in COMPOSITIONS if composition.main in home.documents]


class HomeSkills(SkillManifestProvider):
    """Every skill of the calling session's home, each file checked against the digest it was listed with."""

    async def load_manifests(self) -> Mapping[str, SkillManifest]:
        home = await caller_home()
        return {} if home is None else {name: skill.manifest for name, skill in home.skills.items()}

    async def read_file(self, resource: SkillFileResource) -> bytes:
        from fastmcp.server.dependencies import get_context

        from scripts.mcp_serving.watch import refresh

        if resource.skill_path not in await self.load_manifests():
            raise ResourceError(f"this home no longer holds the skill {resource.skill_path}")
        folder = (await _home()).skills[resource.skill_path].folder
        content = await asyncio.to_thread((folder / resource.file_path).read_bytes)
        if etag(content) != resource.file.digest:
            await refresh(get_context().fastmcp)
            raise ResourceError(f"{resource.uri} changed on disk while it was read: read it again")
        return content


async def complete(
    ref: mt.PromptReference | mt.ResourceTemplateReference,
    argument: mt.CompletionArgument,
    _context: mt.CompletionContext | None,
) -> list[str]:
    """Document ids of the caller's home: those that start with what was typed, then those that hold it."""
    if not isinstance(ref, mt.ResourceTemplateReference) or ref.uri != TEMPLATE or argument.name != "id":
        return []
    home = await caller_home()
    if home is None:
        return []
    typed = argument.value.casefold()
    ids = sorted({key for found in home.documents.values() for key in (found.id, found.group)})
    starting = [key for key in ids if key.casefold().startswith(typed)]
    return [*starting, *(key for key in ids if typed in key.casefold() and key not in starting)]
