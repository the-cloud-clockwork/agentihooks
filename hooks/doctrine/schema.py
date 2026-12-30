from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import cast

from hooks.doctrine.layers import manifesto_roles

FIELDS = ("version", "instructions", "documents", "sections", "kernel", "rules", "templates", "front_door", "skills")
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
    "file",
    "disclosure",
    "enforced_by",
    "version",
    "supersedes",
    "paths",
    "compiled_only",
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
    version: str = ""
    supersedes: tuple[str, ...] = ()
    layer: str = ""
    layer_rank: int = -1
    compiled_only: bool = False

    @property
    def file(self) -> Path | None:
        return self.path

    @property
    def disclosure(self) -> str:
        return self.level

    @property
    def enforced_by(self) -> tuple[str, ...]:
        return self.enforcements


@dataclass(frozen=True)
class Document:
    id: str
    title: str = ""
    path: Path | None = None
    roles: tuple[str, ...] = ()
    cite: str = ""
    layer: str = ""
    layer_rank: int = -1

    @property
    def file(self) -> Path | None:
        return self.path


@dataclass(frozen=True)
class KernelEntry:
    id: str
    text: str
    path: Path | None = None
    heading: str = ""
    level: str = "always"
    roles: tuple[str, ...] = ()
    layer: str = ""
    layer_rank: int = -1

    @property
    def file(self) -> Path | None:
        return self.path

    @property
    def disclosure(self) -> str:
        return self.level


@dataclass(frozen=True)
class RuleEntry(Section):
    pass


@dataclass(frozen=True)
class TemplateEntry:
    id: str
    path: Path
    kind: str = ""
    layer: str = ""
    layer_rank: int = -1

    @property
    def file(self) -> Path:
        return self.path


@dataclass(frozen=True)
class FrontDoor:
    kernel: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    templates: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    skill_roles: Mapping[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])


@dataclass(frozen=True)
class Doctrine:
    documents: Mapping[str, Document] = field(default_factory=dict[str, Document])
    sections: Mapping[str, Section] = field(default_factory=dict[str, Section])
    kernel: Mapping[str, KernelEntry] = field(default_factory=dict[str, KernelEntry])
    rules: Mapping[str, RuleEntry] = field(default_factory=dict[str, RuleEntry])
    templates: Mapping[str, TemplateEntry] = field(default_factory=dict[str, TemplateEntry])
    front_door: FrontDoor = field(default_factory=FrontDoor)
    instructions: str = ""
    layer_names: tuple[str, ...] = ()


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


def aliased(data: object, allowed: Sequence[str]) -> dict[str, object]:
    fields = dict(known(data, allowed))
    for original, current in (("file", "path"), ("disclosure", "level"), ("enforced_by", "enforcements")):
        if original in fields:
            if current in fields and fields[current] != fields[original]:
                raise DoctrineError(f"{original} conflicts with {current}")
            fields[current] = fields.pop(original)
    return fields


def disclosure(fields: Mapping[str, object], default: str = "request") -> str:
    level = text(fields, "level", default)
    if level not in LEVELS:
        raise DoctrineError(f"unknown disclosure level {level}; known: {', '.join(LEVELS)}")
    return level


def human_version(fields: Mapping[str, object]) -> str:
    value = fields.get("version", "")
    if isinstance(value, bool) or not isinstance(value, (str, int, float, date)):
        raise DoctrineError("version must be text, a number or a date")
    return str(value)


def section(data: object, root: Path, identifier: str = "", kind: type[Section] = Section) -> Section:
    fields = aliased(data, SECTION_FIELDS)
    level = disclosure(fields)
    compiled_only = fields.get("compiled_only", False)
    if not isinstance(compiled_only, bool):
        raise DoctrineError("compiled_only must be a boolean")
    digest = text(fields, "digest")
    if level != "request" and not digest and (kind is Section or not text(fields, "path")):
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
        tuple(dict.fromkeys((*names(triggers, "paths"), *names(fields, "paths")))),
        names(triggers, "content"),
        human_version(fields),
        names(fields, "supersedes"),
        compiled_only=compiled_only,
    )


def entries(data: Mapping[str, object], key: str) -> dict[str, object]:
    value = data.get(key, {})
    if isinstance(value, list):
        result: dict[str, object] = {}
        for raw in cast(list[object], value):
            if not isinstance(raw, dict):
                raise DoctrineError(f"{key} entries must be mappings with an id")
            row = cast(dict[str, object], raw)
            identifier = text(row, "id")
            if not identifier or identifier in result:
                raise DoctrineError(f"{key} entry id is missing or repeated: {identifier}")
            result[identifier] = {name: item for name, item in row.items() if name != "id"}
        return result
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and name for name in cast(dict[object, object], value)
    ):
        raise DoctrineError(f"{key} must be a mapping or list of entries")
    return cast(dict[str, object], value)


def document(identifier: str, data: object, root: Path) -> Document:
    fields = aliased(data, ("title", "path", "file", "roles", "cite"))
    path = asset(root, value) if (value := text(fields, "path")) else None
    roles = names(fields, "roles") if "roles" in fields else manifesto_roles(path) if path else ()
    citation = text(fields, "cite")
    return Document(identifier, text(fields, "title", citation), path, roles, citation)


def kernel_entry(identifier: str, data: object, root: Path) -> KernelEntry:
    fields = aliased(data, ("text", "file", "path", "heading", "disclosure", "level", "roles"))
    path = asset(root, value) if (value := text(fields, "path")) else None
    return KernelEntry(
        identifier,
        text(fields, "text"),
        path,
        text(fields, "heading"),
        disclosure(fields, "always"),
        names(fields, "roles"),
    )


def template_entry(identifier: str, data: object, root: Path) -> TemplateEntry:
    fields = aliased(data, ("file", "path", "kind"))
    return TemplateEntry(identifier, asset(root, text(fields, "path")), text(fields, "kind"))


def union(first: tuple[str, ...], last: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*first, *last)))


def merge_front(first: FrontDoor, last: FrontDoor) -> FrontDoor:
    roles = {name: first.skill_roles.get(name, ()) for name in first.skills}
    for name in last.skills:
        incoming = last.skill_roles.get(name, ())
        if name in roles:
            roles[name] = union(roles[name], incoming) if roles[name] and incoming else ()
        else:
            roles[name] = incoming
    return FrontDoor(
        union(first.kernel, last.kernel),
        union(first.rules, last.rules),
        union(first.templates, last.templates),
        union(first.skills, last.skills),
        roles,
    )


def front_door(data: object) -> FrontDoor:
    fields: dict[str, object] = (
        {"skills": cast(list[object], data)}
        if isinstance(data, list)
        else known(data, ("kernel", "rules", "templates", "skills"))
    )
    raw = fields.get("skills", [])
    if not isinstance(raw, list):
        raise DoctrineError("front door skills must be a list")
    result = FrontDoor(names(fields, "kernel"), names(fields, "rules"), names(fields, "templates"))
    for entry in cast(list[object], raw):
        item = {"name": entry} if isinstance(entry, str) else known(entry, ("name", "roles"))
        name = text(item, "name")
        if not name:
            raise DoctrineError("front door skill name is required")
        result = merge_front(result, FrontDoor(skills=(name,), skill_roles={name: names(item, "roles")}))
    return result


def parse(data: object, root: Path) -> Doctrine:
    fields = known(data, FIELDS)
    if type(fields.get("version")) is not int or fields["version"] != 1:
        raise DoctrineError("version must be 1")
    documents = {key: document(key, value, root) for key, value in entries(fields, "documents").items()}
    sections = {key: section(value, root, key) for key, value in entries(fields, "sections").items()}
    kernel = {key: kernel_entry(key, value, root) for key, value in entries(fields, "kernel").items()}
    rules = {
        key: cast(RuleEntry, section(value, root, key, RuleEntry)) for key, value in entries(fields, "rules").items()
    }
    templates = {key: template_entry(key, value, root) for key, value in entries(fields, "templates").items()}
    skills = known(fields.get("skills", {}), ("front_door",))
    front = merge_front(front_door(fields.get("front_door", {})), front_door(skills.get("front_door", [])))
    return Doctrine(documents, sections, kernel, rules, templates, front, text(fields, "instructions"))
