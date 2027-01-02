from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TypeVar

import yaml

from hooks.context import tool_matcher
from hooks.context.injection_budget import units
from hooks.doctrine import budget, index, slicer
from hooks.doctrine.schema import (
    Doctrine,
    DoctrineError,
    Document,
    FrontDoor,
    KernelEntry,
    RuleEntry,
    Section,
    TemplateEntry,
)
from scripts.targets import _common

T = TypeVar("T", bound=Document | Section | KernelEntry | TemplateEntry)
READ_FIRST = (
    "A row only names a document: read it before you say what a rule holds, what to do or what is allowed, "
    "or do or refuse a request."
)
MCP_POINTER = f"Read a row with read resource at its doctrine:// address, its name in place of the {index.MARK}"


@dataclass(frozen=True)
class Trigger:
    id: str
    digest: str
    tools: tuple[str, ...]
    paths: tuple[str, ...]
    content: tuple[str, ...]


@dataclass(frozen=True)
class Compiled:
    kernel: str
    role: str
    path_rules: Mapping[str, str]
    instructions_files: Mapping[str, str]
    triggers: Mapping[str, Trigger]
    index: str
    front_door: FrontDoor
    manifestos: Mapping[str, str] = field(default_factory=dict[str, str])


def _ranked(groups: Sequence[Mapping[str, T]]) -> dict[str, tuple[int, int, T]]:
    held: dict[str, tuple[int, int, T]] = {}
    for layer, group in enumerate(groups):
        for identifier, item in group.items():
            held[identifier] = (layer, item.layer_rank, item)
    return held


def _ordered(groups: Sequence[Mapping[str, T]]) -> dict[str, T]:
    held = _ranked(groups)
    return {
        identifier: held[identifier][2]
        for identifier in sorted(held, key=lambda key: (held[key][0], held[key][1], key))
    }


def _check(kind: str, text: str, sources: Sequence[tuple[str, str]] = ()) -> str:
    if violation := budget.measure(kind, text):
        detail = "; sources: " + ", ".join(f"{name}={units(source)}" for name, source in sources) if sources else ""
        raise DoctrineError(
            f"{kind} budget exceeded: {violation.actual} > {violation.limit}{detail}; curate source text"
        )
    return text


def folded(items: Sequence[Section]) -> Section:
    """One rule from the entries the layers write for it, first layer first: the last words, and what the last
    declared rule entry says of level, tools, paths and roles."""
    chosen = next((item for item in reversed(items) if isinstance(item, RuleEntry)), items[-1])
    return replace(
        chosen,
        id=index.canonical(chosen.id),
        digest=next((item.digest for item in reversed(items) if item.digest), ""),
        title=next((item.title for item in reversed(items) if item.title), ""),
    )


def fold(sections: Iterable[tuple[tuple[int, int], Section]]) -> list[Section]:
    """The sections with each rule under one id, in layer then id order."""
    held: dict[str, list[tuple[tuple[int, int], Section]]] = {}
    for place, section in sections:
        held.setdefault(index.canonical(section.id), []).append((place, section))
    ranked = sorted((max(place for place, _ in items), name) for name, items in held.items())
    return [folded([item for _, item in sorted(held[name], key=lambda row: row[0])]) for _, name in ranked]


def _sections(layers: Sequence[Doctrine], roles: set[str] | None, documents: Mapping[str, Document]) -> list[Section]:
    sections = _ranked([dict(layer.sections) | dict(layer.rules) for layer in layers])
    result: list[tuple[tuple[int, int], Section]] = []
    for identifier, (layer, rank, item) in sections.items():
        held = index.owner(identifier, documents, item.document)
        selected = item.roles
        if selected is None:
            selected = documents[held].roles if held in documents else ()
        if roles is None or not selected or roles.intersection(selected):
            result.append(((layer, rank), replace(item, id=identifier, roles=selected)))
    return fold(result)


def _printed(section: Section, entry: KernelEntry | None) -> bool:
    """Whether the kernel entry of a section puts the section's whole text into the start, not its digest or a part."""
    if entry is None or entry.text or entry.path is None:
        return False
    if section.path is None:
        return True
    return slicer.passage(section.path.read_text(), section.heading) == slicer.kernel_text(entry).strip()


def _front_door(layers: Sequence[Doctrine]) -> FrontDoor:
    return FrontDoor(
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.kernel))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.rules))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.templates))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.skills))),
    )


def _by_path(section: Section) -> bool:
    return bool(section.paths) and isinstance(section, RuleEntry)


def _path_rule(section: Section) -> str:
    text = section.text or (section.path.read_bytes().decode() if section.path is not None else section.digest)
    paths = yaml.safe_dump({"paths": list(section.paths)}, sort_keys=True).rstrip()
    return f"---\n{paths}\n---\n\n{text}"


def _identity(names: list[str]) -> str:
    return _common.identity_preamble(list(dict.fromkeys(names)))


def compile(
    doctrine: Doctrine | Sequence[Doctrine],
    chain_roles: Sequence[tuple[str, str | Path]],
    harness: str,
    every_role: bool = False,
) -> Compiled:
    """With *every_role* the sections of every role are kept, as a chain without a package role receives them."""
    if harness not in ("claude", "codex"):
        raise DoctrineError(f"unsupported disclosure harness: {harness}")
    layers = [doctrine] if isinstance(doctrine, Doctrine) else list(doctrine)
    names = [name for name, _ in chain_roles]
    documents = _ordered([layer.documents for layer in layers])
    sections = _sections(layers, None if every_role else set(names), documents)
    kernel_entries = _ordered([layer.kernel for layer in layers])
    floors = {index.canonical(identifier): entry for identifier, entry in kernel_entries.items()}
    discovery = index.build([item for item in sections if not _printed(item, floors.get(item.id))], documents)
    kernel = [_identity(names), *(slicer.kernel_text(entry) for entry in kernel_entries.values())]
    kernel.extend(
        section.digest
        for section in sections
        if section.level == "always" and not section.paths and section.id not in floors
    )
    if discovery:
        kernel.extend((READ_FIRST, discovery))
    kernel.append(MCP_POINTER)
    whole = slicer.whole_paths(kernel_entries.values())
    role_sources = [
        (name, source.read_bytes().decode() if isinstance(source, Path) else source)
        for name, source in chain_roles
        if not isinstance(source, Path) or source.resolve() not in whole
    ]
    role = [source for _, source in role_sources]
    role.extend(section.digest for section in sections if section.level == "role")
    triggers: dict[str, Trigger] = {}
    for section in sections:
        if section.level == "trigger" or (section.level == "request" and _by_path(section)):
            for token in section.triggers:
                tool_matcher.parse(token)
            triggers[section.id] = Trigger(
                section.id, _check("trigger", section.digest), section.triggers, section.paths, section.content
            )
    instructions = {
        key: template.path.read_bytes().decode()
        for key, template in _ordered([layer.templates for layer in layers]).items()
    }
    if text := next((layer.instructions for layer in reversed(layers) if layer.instructions), ""):
        instructions["CLAUDE.md" if harness == "claude" else "AGENTS.md"] = text
    return Compiled(
        _check("kernel", "\n\n".join(kernel)),
        _check("role", "\n\n".join(role), role_sources),
        {
            section.id: _path_rule(section)
            for section in sections
            if _by_path(section) or (section.paths and section.level != "trigger")
        },
        instructions,
        triggers,
        discovery,
        _front_door(layers),
        index.manifestos(documents),
    )
