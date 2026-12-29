from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

import yaml

from hooks.context import tool_matcher
from hooks.context.injection_budget import units
from hooks.doctrine import budget, index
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
MCP_POINTER = "Read doctrine on demand with the agentihooks MCP doctrine_read tool using the doctrine:// address."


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


def _ordered(groups: Sequence[Mapping[str, T]]) -> dict[str, T]:
    held: dict[str, tuple[int, int, T]] = {}
    for layer, group in enumerate(groups):
        for identifier, item in group.items():
            held[identifier] = (layer, item.layer_rank, item)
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


def _sections(layers: Sequence[Doctrine], roles: set[str]) -> list[Section]:
    documents = _ordered([layer.documents for layer in layers])
    sections = _ordered([dict(layer.sections) | dict(layer.rules) for layer in layers])
    result: list[Section] = []
    for identifier, item in sections.items():
        owner = item.document or next(
            (
                name
                for name in sorted(documents, key=lambda name: (-len(name), name))
                if identifier.startswith(f"{name}.")
            ),
            "",
        )
        selected = item.roles
        if selected is None:
            selected = documents[owner].roles if owner in documents else ()
        if not selected or roles.intersection(selected):
            result.append(replace(item, id=identifier, roles=selected))
    return result


def _front_door(layers: Sequence[Doctrine]) -> FrontDoor:
    return FrontDoor(
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.kernel))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.rules))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.templates))),
        tuple(dict.fromkeys(key for layer in layers for key in sorted(layer.front_door.skills))),
    )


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
) -> Compiled:
    if harness not in ("claude", "codex"):
        raise DoctrineError(f"unsupported disclosure harness: {harness}")
    layers = [doctrine] if isinstance(doctrine, Doctrine) else list(doctrine)
    names = [name for name, _ in chain_roles]
    sections = _sections(layers, set(names))
    discovery = index.build(sections)
    kernel_entries = _ordered([layer.kernel for layer in layers])
    kernel = [_identity(names), *(entry.text for entry in kernel_entries.values())]
    kernel.extend(section.digest for section in sections if section.level == "always" and not section.paths)
    kernel.extend(part for part in (discovery, MCP_POINTER) if part)
    role_sources = [
        (name, source.read_bytes().decode() if isinstance(source, Path) else source) for name, source in chain_roles
    ]
    role = [source for _, source in role_sources]
    role.extend(section.digest for section in sections if section.level == "role")
    triggers: dict[str, Trigger] = {}
    for section in sections:
        if section.level == "trigger":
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
            if section.paths and (isinstance(section, RuleEntry) or section.level != "trigger")
        },
        instructions,
        triggers,
        discovery,
        _front_door(layers),
    )
