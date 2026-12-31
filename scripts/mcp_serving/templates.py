from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.machinery import BYTECODE_SUFFIXES
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from fastmcp import FastMCP
from fastmcp.resources import Resource, ResourceContent, ResourceResult, ResourceTemplate
from fastmcp.server.providers import Provider
from fastmcp.utilities.versions import VersionSpec
from mcp import types as mt
from pydantic import AnyUrl

from hooks.context import profile_chain
from hooks.doctrine import layers as doctrine_layers
from hooks.doctrine import schema
from hooks.mcp._library import caller_home

__all__ = ["TemplatesProvider", "register"]

TEMPLATE = "template://{kind}/{name}{?format}"
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
MIME = {".md": "text/markdown", ".json": "application/json", ".yaml": "application/yaml", ".yml": "application/yaml"}


def _parts(identifier: str) -> tuple[str, str]:
    parts = identifier.split("/")
    if len(parts) != 2 or any(not PART.fullmatch(part) or ".." in part for part in parts):
        raise ValueError("invalid template id; use kind/name")
    return parts[0], parts[1]


def _source(root: Path, relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or any(part in ("", ".", "..") or part.startswith(".") for part in path.parts):
        raise ValueError("template path must stay inside its layer")
    file = root / path
    if any((root / Path(*path.parts[:end])).is_symlink() for end in range(1, len(path.parts) + 1)):
        raise ValueError("template paths cannot contain symlinks")
    if not file.resolve().is_relative_to(root) or not file.is_file():
        raise ValueError("template path must name a file inside its layer")
    return file


def _mime(file: Path) -> str:
    return MIME.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "text/plain"


@dataclass(frozen=True)
class _Entry:
    root: Path
    file: Path
    kind: str
    name: str

    def text(self) -> str:
        return _source(self.root, self.file.relative_to(self.root).as_posix()).read_text(encoding="utf-8")


def _entries(layers: Sequence[Path]) -> dict[str, _Entry]:
    found: dict[str, _Entry] = {}
    for root in layers:
        directory = root / "templates"
        for file in sorted(directory.rglob("*")) if directory.is_dir() else ():
            if (
                not file.is_file()
                or file.is_symlink()
                or file.suffix in BYTECODE_SUFFIXES
                or any(part.startswith(".") for part in file.relative_to(root).parts)
            ):
                continue
            relative = file.relative_to(directory)
            kind = relative.parts[0] if len(relative.parts) > 1 else file.stem.split("-", 1)[0]
            name = file.stem
            identifier = f"{kind}/{name}"
            _parts(identifier)
            source = _source(root, file.relative_to(root).as_posix())
            found[identifier] = _Entry(root, source, kind, name)
        sidecar = root / "doctrine.yaml"
        if not sidecar.is_file():
            continue
        document = yaml.safe_load(_source(root, "doctrine.yaml").read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("doctrine sidecar must be a mapping")
        templates = cast(dict[str, object], document).get("templates", {})
        if not isinstance(templates, dict):
            raise ValueError("sidecar templates must map ids to paths")
        for identifier, value in cast(dict[object, object], templates).items():
            if not isinstance(identifier, str):
                raise ValueError("sidecar templates must have string ids")
            fields = {"path": value} if isinstance(value, str) else schema.aliased(value, ("file", "path", "kind"))
            entry = schema.template_entry(identifier, fields, root)
            key = identifier if "/" in identifier else f"{entry.kind or entry.path.stem.split('-', 1)[0]}/{identifier}"
            kind, name = _parts(key)
            found[key] = _Entry(root, _source(root, schema.text(fields, "path")), kind, name)
    return found


def _caller_entries(home: Path) -> dict[str, _Entry] | None:
    chain = profile_chain.rendered_chain(home)
    if not chain:
        return None
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", name) or ".." in name for name in chain):
        raise ValueError("invalid rendered profile chain")
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    bundle = cast(Callable[[dict[str, Any], Mapping[str, str]], Path | None], profile_chain.bundle_path)(
        state, os.environ
    )
    shared = cast(Callable[[dict[str, Any], Mapping[str, str]], Path | None], profile_chain.shared_bundle_path)(
        state, os.environ
    )
    user = cast(Callable[[dict[str, Any], Mapping[str, str]], Path | None], profile_chain.user_bundle_path)(
        state, os.environ
    )
    linked = cast(Callable[[dict[str, Any]], dict[str, Path]], profile_chain.linked_profiles)(state)
    dirs = profile_chain.rendered_dirs(bundle, ",".join(chain), linked, user, shared)
    global_layers = [
        (name, profile_chain.layer_root(root)) for name, root in (("shared", shared), ("user", user)) if root
    ]
    roots = doctrine_layers.roots(
        profile_chain.layer_root(bundle) if bundle else None,
        [*global_layers, *profile_chain.unlayered(dirs, (bundle, shared, user))],
    )
    return _entries(tuple(layer.root.resolve() for layer in roots))


class _TemplateResource(Resource):
    entry: _Entry

    async def read(self) -> ResourceResult:
        text = await asyncio.to_thread(self.entry.text)
        return ResourceResult([ResourceContent(text, mime_type=self.mime_type)])


class TemplatesProvider(Provider):
    def __init__(self, layers: Sequence[Path] | None = None) -> None:
        super().__init__()
        self.layers = tuple(root.resolve() for root in layers) if layers is not None else None
        self.invalidate()

    def invalidate(self) -> None:
        self._entries = _entries(self.layers) if self.layers is not None else {}

    async def _current(self) -> dict[str, _Entry] | None:
        if self.layers is not None:
            return self._entries
        home = await caller_home()
        return None if home is None else await asyncio.to_thread(_caller_entries, home.root)

    async def index(self) -> ResourceResult:
        current = await self._current()
        if current is None:
            raise ValueError("templates require a rendered caller home")
        entries = [
            {
                "id": key,
                "kind": entry.kind,
                "name": entry.name,
                "uri": f"template://{key}",
                "mime_type": _mime(entry.file),
            }
            for key, entry in sorted(current.items())
        ]
        return ResourceResult([ResourceContent(json.dumps(entries), mime_type="application/json")])

    async def _list_resources(self) -> Sequence[Resource]:
        current = await self._current()
        if current is None:
            return []
        index = Resource.from_function(
            self.index, "template://index", name="templates", mime_type="application/json", tags={"template"}
        )
        return [
            index,
            *(
                _TemplateResource(
                    uri=AnyUrl(f"template://{key}"),
                    name=key,
                    mime_type=_mime(entry.file),
                    tags={"template"},
                    entry=entry,
                )
                for key, entry in sorted(current.items())
            ),
        ]

    async def _get_resource(self, uri: str, version: VersionSpec | None = None) -> Resource | None:
        return await super()._get_resource(uri, version) if uri.startswith("template://") else None

    async def _list_resource_templates(self) -> Sequence[ResourceTemplate]:
        if self.layers is None:
            home = await caller_home()
            if home is None or not await asyncio.to_thread(profile_chain.rendered_chain, home.root):
                return []
        return [ResourceTemplate.from_function(self.read, TEMPLATE, name="template", tags={"template"})]

    async def read(self, kind: str, name: str, format: Literal["md", "json", "text"] | None = None) -> ResourceResult:
        identifier = f"{kind}/{name}"
        _parts(identifier)
        current = await self._current()
        if current is None or identifier not in current:
            raise ValueError("unknown template; call template://index")
        entry = current[identifier]
        text = await asyncio.to_thread(entry.text)
        mime_type = _mime(entry.file)
        if format == "json":
            value = json.loads(text) if entry.file.suffix.lower() == ".json" else {"id": identifier, "content": text}
            text, mime_type = json.dumps(value), "application/json"
        elif format == "md":
            mime_type = "text/markdown"
        elif format == "text":
            mime_type = "text/plain"
        elif format is not None:
            raise ValueError("template format must be md, json or text")
        return ResourceResult([ResourceContent(text, mime_type=mime_type)])

    async def complete(
        self,
        ref: mt.PromptReference | mt.ResourceTemplateReference,
        argument: mt.CompletionArgument,
        context: mt.CompletionContext | None,
    ) -> list[str] | None:
        if not isinstance(ref, mt.ResourceTemplateReference) or ref.uri != TEMPLATE:
            return None
        current = await self._current()
        if current is None:
            return []
        arguments = context.arguments if context and context.arguments else {}
        if argument.name == "name":
            options = {
                entry.name for entry in current.values() if not arguments.get("kind") or entry.kind == arguments["kind"]
            }
        elif argument.name == "kind":
            options = {entry.kind for entry in current.values()}
        elif argument.name == "format":
            options = {"md", "json", "text"}
        else:
            return None
        return sorted(option for option in options if option.startswith(argument.value))


def register(mcp: FastMCP[Any], categories: Sequence[str]) -> None:
    if "disclosure" not in categories:
        return
    from scripts.mcp_serving import content

    provider = TemplatesProvider()
    mcp.add_provider(provider)

    async def complete(
        ref: mt.PromptReference | mt.ResourceTemplateReference,
        argument: mt.CompletionArgument,
        context: mt.CompletionContext | None,
    ) -> list[str] | None:
        result = await provider.complete(ref, argument, context)
        return await content.complete(ref, argument, context) if result is None else result

    mcp.completion(complete)
