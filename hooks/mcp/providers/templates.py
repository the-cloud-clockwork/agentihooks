from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import yaml
from fastmcp.resources import Resource, ResourceContent, ResourceResult, ResourceTemplate
from fastmcp.server.providers import Provider
from mcp import types as mt
from pydantic import AnyUrl

__all__ = ["TemplatesProvider"]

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
        for identifier, relative in cast(dict[object, object], templates).items():
            if not isinstance(identifier, str) or not isinstance(relative, str):
                raise ValueError("sidecar templates must map ids to paths")
            kind, name = _parts(identifier)
            found[identifier] = _Entry(root, _source(root, relative), kind, name)
    return found


class _TemplateResource(Resource):
    entry: _Entry

    async def read(self) -> ResourceResult:
        return ResourceResult([ResourceContent(self.entry.text(), mime_type=self.mime_type)])


class TemplatesProvider(Provider):
    def __init__(self, layers: Sequence[Path]) -> None:
        super().__init__()
        self.layers = tuple(root.resolve() for root in layers)
        self.invalidate()

    def invalidate(self) -> None:
        self._entries = _entries(self.layers)

    def index(self) -> ResourceResult:
        entries = [
            {
                "id": key,
                "kind": entry.kind,
                "name": entry.name,
                "uri": f"template://{key}",
                "mime_type": _mime(entry.file),
            }
            for key, entry in sorted(self._entries.items())
        ]
        return ResourceResult([ResourceContent(json.dumps(entries), mime_type="application/json")])

    async def _list_resources(self) -> Sequence[Resource]:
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
                for key, entry in sorted(self._entries.items())
            ),
        ]

    async def _list_resource_templates(self) -> Sequence[ResourceTemplate]:
        return [ResourceTemplate.from_function(self.read, TEMPLATE, name="template", tags={"template"})]

    def read(self, kind: str, name: str, format: Literal["md", "json", "text"] | None = None) -> ResourceResult:
        identifier = f"{kind}/{name}"
        _parts(identifier)
        if identifier not in self._entries:
            raise ValueError("unknown template; call template://index")
        entry = self._entries[identifier]
        text = entry.text()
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
        arguments = context.arguments if context and context.arguments else {}
        if argument.name == "name":
            options = {
                entry.name
                for entry in self._entries.values()
                if not arguments.get("kind") or entry.kind == arguments["kind"]
            }
        elif argument.name == "kind":
            options = {entry.kind for entry in self._entries.values()}
        elif argument.name == "format":
            options = {"md", "json", "text"}
        else:
            return None
        return sorted(option for option in options if option.startswith(argument.value))
