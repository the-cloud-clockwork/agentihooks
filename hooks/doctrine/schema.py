from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from hooks.doctrine.layers import manifesto_roles

FIELDS = ("version", "instructions", "documents", "sections", "kernel", "rules", "templates", "front_door")
LEVELS = ("always", "role", "trigger", "request")
SECTION_FIELDS = (
    "digest",
    "triggers",
    "enforcements",
    "assets",
    "level",
    "roles",
    "document",
    "title",
    "text",
    "path",
    "heading",
)


class DoctrineError(ValueError):
    pass


@dataclass(frozen=True)
class Section:
    digest: str
    triggers: tuple[str, ...]
    enforcements: tuple[str, ...]
    assets: Mapping[str, Path]
    id: str = ""
    level: str = "request"
    roles: tuple[str, ...] | None = None
    document: str = ""
    title: str = ""
    text: str = ""
    path: Path | None = None
    heading: str = ""
    paths: tuple[str, ...] = ()
    content: tuple[str, ...] = ()


@dataclass(frozen=True)
class Document:
    id: str
    title: str = ""
    path: Path | None = None
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class KernelEntry:
    id: str
    text: str


@dataclass(frozen=True)
class RuleEntry(Section):
    pass


@dataclass(frozen=True)
class TemplateEntry:
    id: str
    path: Path


@dataclass(frozen=True)
class FrontDoor:
    kernel: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    templates: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class Doctrine:
    documents: Mapping[str, Document] = field(default_factory=dict[str, Document])
    sections: Mapping[str, Section] = field(default_factory=dict[str, Section])
    kernel: Mapping[str, KernelEntry] = field(default_factory=dict[str, KernelEntry])
    rules: Mapping[str, RuleEntry] = field(default_factory=dict[str, RuleEntry])
    templates: Mapping[str, TemplateEntry] = field(default_factory=dict[str, TemplateEntry])
    front_door: FrontDoor = field(default_factory=FrontDoor)
    instructions: str = ""


def known(data: object, fields: Sequence[str]) -> dict[str, object]:
    if not isinstance(data, dict):
        raise DoctrineError(f"must be a mapping of {', '.join(fields)}")
    if unknown := sorted(str(key) for key in cast(dict[object, object], data) if key not in fields):
        raise DoctrineError(f"key {unknown[0]} is unknown; known: {', '.join(fields)}")
    return cast(dict[str, object], data)


def names(data: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in cast(list[object], value)):
        raise DoctrineError(f"{key} must be a list of names")
    return tuple(dict.fromkeys(cast(list[str], value)))


def text(data: Mapping[str, object], key: str, default: str = "") -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise DoctrineError(f"{key} must be text")
    return " ".join(value.split()) if key == "digest" else value.strip()


def asset(root: Path, name: str) -> Path:
    found = (root / name).resolve()
    if ".." in Path(name).parts or not found.is_relative_to(root.resolve()):
        raise DoctrineError(f"unsafe asset path {name}")
    if not found.is_file():
        raise DoctrineError(f"missing asset {name}")
    return found


def section(data: object, root: Path, identifier: str = "", kind: type[Section] = Section) -> Section:
    fields = known(data, SECTION_FIELDS)
    level = text(fields, "level", "request")
    if level not in LEVELS:
        raise DoctrineError(f"unknown disclosure level {level}; known: {', '.join(LEVELS)}")
    digest = text(fields, "digest")
    if level != "request" and not digest:
        raise DoctrineError(f"digest is required for disclosure level {level}")
    raw = fields.get("triggers", [])
    triggers: dict[str, object] = (
        known(cast(dict[object, object], raw), ("tools", "paths", "content")) if isinstance(raw, dict) else {}
    )
    tools = names(triggers, "tools") if isinstance(raw, dict) else names(fields, "triggers")
    return kind(
        digest,
        tools,
        names(fields, "enforcements"),
        {name: asset(root, name) for name in names(fields, "assets")},
        identifier,
        level,
        names(fields, "roles") if "roles" in fields else None,
        text(fields, "document"),
        text(fields, "title"),
        text(fields, "text"),
        asset(root, value) if (value := text(fields, "path")) else None,
        text(fields, "heading"),
        names(triggers, "paths"),
        names(triggers, "content"),
    )


def entries(data: Mapping[str, object], key: str) -> dict[str, object]:
    value = data.get(key, {})
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and name for name in cast(dict[object, object], value)
    ):
        raise DoctrineError(f"{key} must be a mapping of ids")
    return cast(dict[str, object], value)


def document(identifier: str, data: object, root: Path) -> Document:
    fields = known(data, ("title", "path", "roles"))
    path = asset(root, value) if (value := text(fields, "path")) else None
    roles = names(fields, "roles") if "roles" in fields else manifesto_roles(path) if path else ()
    return Document(identifier, text(fields, "title"), path, roles)


def parse(data: object, root: Path) -> Doctrine:
    fields = known(data, FIELDS)
    if type(fields.get("version")) is not int or fields["version"] != 1:
        raise DoctrineError("version must be 1")
    documents = {key: document(key, value, root) for key, value in entries(fields, "documents").items()}
    sections = {key: section(value, root, key) for key, value in entries(fields, "sections").items()}
    kernel = {
        key: KernelEntry(key, text(known(value, ("text",)), "text")) for key, value in entries(fields, "kernel").items()
    }
    rules = {
        key: cast(RuleEntry, section(value, root, key, RuleEntry)) for key, value in entries(fields, "rules").items()
    }
    templates = {
        key: TemplateEntry(key, asset(root, text(known(value, ("path",)), "path")))
        for key, value in entries(fields, "templates").items()
    }
    raw_front = fields.get("front_door", {})
    front: dict[str, object] = (
        {"skills": cast(list[object], raw_front)}
        if isinstance(raw_front, list)
        else known(raw_front, ("kernel", "rules", "templates", "skills"))
    )
    return Doctrine(
        documents,
        sections,
        kernel,
        rules,
        templates,
        FrontDoor(names(front, "kernel"), names(front, "rules"), names(front, "templates"), names(front, "skills")),
        text(fields, "instructions"),
    )
