from __future__ import annotations

import sys
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

import yaml

from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import (
    Doctrine,
    DoctrineError,
    Document,
    KernelEntry,
    Section,
    TemplateEntry,
    merge_front,
    parse,
)

_Entry = TypeVar("_Entry", bound=Document | Section | KernelEntry | TemplateEntry)


@dataclass(frozen=True)
class Cached:
    files: tuple[Path, ...]
    stamp: tuple[tuple[int, int, int] | None, ...]
    doctrine: Doctrine


_CACHE: OrderedDict[tuple[Layer, ...], Cached] = OrderedDict()


def _stamp(files: tuple[Path, ...]) -> tuple[tuple[int, int, int] | None, ...]:
    return tuple(
        (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size) if (stat := path.stat()) else None for path in files
    )


def _signature(files: tuple[Path, ...]) -> tuple[tuple[int, int, int] | None, ...]:
    stamps: list[tuple[int, int, int] | None] = []
    for path in files:
        try:
            stamps.extend(_stamp((path,)))
        except FileNotFoundError:
            stamps.append(None)
    return tuple(stamps)


def _inherit_roles(doctrine: Doctrine) -> Doctrine:
    documents = sorted(doctrine.documents, key=len, reverse=True)
    sections = dict(doctrine.sections)
    for identifier, item in sections.items():
        owner = item.document or next((name for name in documents if identifier.startswith(f"{name}.")), "")
        if item.roles is None:
            roles = doctrine.documents[owner].roles if owner in doctrine.documents else ()
            sections[identifier] = replace(item, roles=roles)
    return replace(doctrine, sections=sections)


def _source(doctrine: Doctrine, layer: Layer, rank: int) -> Doctrine:
    return replace(
        doctrine,
        documents={key: replace(item, layer=layer.name, layer_rank=rank) for key, item in doctrine.documents.items()},
        sections={key: replace(item, layer=layer.name, layer_rank=rank) for key, item in doctrine.sections.items()},
        kernel={key: replace(item, layer=layer.name, layer_rank=rank) for key, item in doctrine.kernel.items()},
        rules={key: replace(item, layer=layer.name, layer_rank=rank) for key, item in doctrine.rules.items()},
        templates={key: replace(item, layer=layer.name, layer_rank=rank) for key, item in doctrine.templates.items()},
    )


def _ordered(entries: Mapping[str, _Entry]) -> dict[str, _Entry]:
    return dict(sorted(entries.items(), key=lambda row: (row[1].layer_rank, row[0])))


def load(layers: Sequence[Layer]) -> Doctrine:
    key = tuple(layers)
    if (cached := _CACHE.get(key)) is not None and _signature(cached.files) == cached.stamp:
        _CACHE.move_to_end(key)
        return cached.doctrine
    merged = Doctrine(layer_names=tuple(layer.name for layer in layers))
    files = {layer.root / "doctrine.yaml" for layer in layers}
    for rank, layer in enumerate(layers):
        path = layer.root / "doctrine.yaml"
        if not path.is_file():
            continue
        try:
            found = _source(parse(yaml.safe_load(path.read_text()), layer.root), layer, rank)
        except yaml.YAMLError as exc:
            raise DoctrineError(f"{path}: is not valid YAML: {exc}") from exc
        except ValueError as exc:
            raise DoctrineError(f"{path}: {exc}") from exc
        files.update(doc.path for doc in found.documents.values() if doc.path is not None)
        files.update(template.path for template in found.templates.values())
        files.update(
            item.path
            for item in (*found.sections.values(), *found.rules.values(), *found.kernel.values())
            if item.path is not None
        )
        files.update(path for section in found.sections.values() for path in section.assets.values())
        front = merge_front(merged.front_door, found.front_door)
        merged = Doctrine(
            dict(merged.documents) | dict(found.documents),
            dict(merged.sections) | dict(found.sections),
            dict(merged.kernel) | dict(found.kernel),
            dict(merged.rules) | dict(found.rules),
            dict(merged.templates) | dict(found.templates),
            front,
            found.instructions or merged.instructions,
            merged.layer_names,
        )
    merged = _inherit_roles(merged)
    merged = replace(
        merged,
        documents=_ordered(merged.documents),
        sections=_ordered(merged.sections),
        kernel=_ordered(merged.kernel),
        rules=_ordered(merged.rules),
        templates=_ordered(merged.templates),
    )
    ordered = tuple(sorted(files))
    _CACHE[key] = Cached(ordered, _signature(ordered), merged)
    _CACHE.move_to_end(key)
    if len(_CACHE) > 32:
        _CACHE.popitem(last=False)
    return merged


def own_sections(root: Path) -> dict[str, tuple[Section, Path]]:
    """The numbered sections the doctrine file of *root* cuts from a document of its own, each with that document's
    file. A manifesto is no such document: it has ids of its own."""
    held = load([Layer(root.name, root)])
    return {
        key: (section, path)
        for key, section in held.sections.items()
        if (owner := held.documents.get(section.document)) is not None
        and (path := owner.path) is not None
        and path.parent.name != "manifestos"
    }


def own_files(root: Path) -> list[Path]:
    """The files that hold the own sections of *root*. A doctrine file this build cannot read is warned of and left
    out: a home without disclosure starts without it."""
    try:
        return list(dict.fromkeys(path for _, path in own_sections(root).values()))
    except DoctrineError as exc:
        print(f"WARNING: {exc}; the start text goes without the sections it names", file=sys.stderr)
        return []
