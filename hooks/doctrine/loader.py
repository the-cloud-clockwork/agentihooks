from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine, DoctrineError, FrontDoor, parse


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


def _union(first: tuple[str, ...], last: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*first, *last)))


def _inherit_roles(doctrine: Doctrine) -> Doctrine:
    documents = sorted(doctrine.documents, key=len, reverse=True)
    sections = dict(doctrine.sections)
    for identifier, item in sections.items():
        owner = item.document or next((name for name in documents if identifier.startswith(f"{name}.")), "")
        if item.roles is None:
            roles = doctrine.documents[owner].roles if owner in doctrine.documents else ()
            sections[identifier] = replace(item, roles=roles)
    return replace(doctrine, sections=sections)


def load(layers: Sequence[Layer]) -> Doctrine:
    key = tuple(layers)
    if (cached := _CACHE.get(key)) is not None and _signature(cached.files) == cached.stamp:
        _CACHE.move_to_end(key)
        return cached.doctrine
    merged = Doctrine()
    files = {layer.root / "doctrine.yaml" for layer in layers}
    for layer in layers:
        path = layer.root / "doctrine.yaml"
        if not path.is_file():
            continue
        try:
            found = parse(yaml.safe_load(path.read_text()), layer.root)
        except (yaml.YAMLError, ValueError) as exc:
            raise DoctrineError(f"{path}: {exc}") from exc
        files.update(doc.path for doc in found.documents.values() if doc.path is not None)
        files.update(template.path for template in found.templates.values())
        files.update(item.path for item in (*found.sections.values(), *found.rules.values()) if item.path is not None)
        files.update(path for section in found.sections.values() for path in section.assets.values())
        front = FrontDoor(
            _union(merged.front_door.kernel, found.front_door.kernel),
            _union(merged.front_door.rules, found.front_door.rules),
            _union(merged.front_door.templates, found.front_door.templates),
            _union(merged.front_door.skills, found.front_door.skills),
        )
        merged = Doctrine(
            dict(merged.documents) | dict(found.documents),
            dict(merged.sections) | dict(found.sections),
            dict(merged.kernel) | dict(found.kernel),
            dict(merged.rules) | dict(found.rules),
            dict(merged.templates) | dict(found.templates),
            front,
            found.instructions or merged.instructions,
        )
    merged = _inherit_roles(merged)
    ordered = tuple(sorted(files))
    _CACHE[key] = Cached(ordered, _signature(ordered), merged)
    _CACHE.move_to_end(key)
    if len(_CACHE) > 32:
        _CACHE.popitem(last=False)
    return merged
