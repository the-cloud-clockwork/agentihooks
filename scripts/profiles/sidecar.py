"""A layer's ``doctrine.yaml``: digests, triggers, enforcement names and assets for the doctrine sections it names."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from hooks.context import conditions, profile_chain, tool_matcher

NAME = "doctrine.yaml"
VERSION = 1
FIELDS = ("version", "instructions", "sections")
SECTION_FIELDS = ("digest", "triggers", "enforcements", "assets")
PACKAGE = profile_chain.BUILT_IN_PROFILES / "package"


class DoctrineError(ValueError):
    pass


@dataclass(frozen=True)
class Section:
    digest: str
    triggers: tuple[str, ...]
    enforcements: tuple[str, ...]
    assets: Mapping[str, Path]


@dataclass(frozen=True)
class Sidecar:
    path: Path
    instructions: str
    sections: Mapping[str, Section]


def asset(root: Path, name: str) -> Path:
    """The file *name* means inside *root*; refuses a path that leaves it."""
    found = (root / name).resolve()
    if ".." in PurePosixPath(name).parts or not found.is_relative_to(root.resolve()):
        raise DoctrineError(f"unsafe asset path {name}")
    return found


def _known(value: Mapping[object, object], fields: Sequence[str]) -> dict[str, object]:
    if unknown := sorted(str(key) for key in value if key not in fields):
        raise DoctrineError(f"key {unknown[0]} is unknown; known: {', '.join(fields)}")
    return cast(dict[str, object], value)


def _text(fields: Mapping[str, object], key: str) -> str:
    value = fields.get(key, "")
    if not isinstance(value, str):
        raise DoctrineError(f"{key} must be text")
    return " ".join(value.split()) if key == "digest" else value.strip()


def _names(fields: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = fields.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in cast(list[object], value)):
        raise DoctrineError(f"{key} must be a list of names")
    return tuple(dict.fromkeys(cast(list[str], value)))


def _section(root: Path, raw: object, registry: frozenset[str]) -> Section:
    if not isinstance(raw, dict):
        raise DoctrineError(f"must be a mapping of {', '.join(SECTION_FIELDS)}")
    fields = _known(cast(dict[object, object], raw), SECTION_FIELDS)
    triggers = _names(fields, "triggers")
    for trigger in triggers:
        try:
            tool_matcher.parse(trigger)
        except ValueError as exc:
            raise DoctrineError(f"broken trigger: {exc}") from exc
    enforcements = _names(fields, "enforcements")
    if unknown := [name for name in enforcements if name not in registry]:
        raise DoctrineError(f"unknown enforcement {unknown[0]}")
    assets = {name: asset(root, name) for name in _names(fields, "assets")}
    if missing := [name for name, path in assets.items() if not path.is_file()]:
        raise DoctrineError(f"missing asset {missing[0]}")
    return Section(_text(fields, "digest"), triggers, enforcements, assets)


def _document(path: Path) -> dict[str, object]:
    import yaml

    try:
        loaded: object = yaml.safe_load(path.read_text())
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise DoctrineError(f"is not valid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise DoctrineError(f"must be a mapping of {', '.join(FIELDS)}")
    fields = _known(cast(dict[object, object], loaded), FIELDS)
    if type(fields.get("version")) is not int or fields["version"] != VERSION:
        raise DoctrineError(f"version must be {VERSION}")
    return fields


def load(root: Path, registry: frozenset[str]) -> Sidecar | None:
    """The sidecar *root* ships, validated against the known enforcement names, or None when it ships none."""
    path = root / NAME
    if not path.is_file():
        return None
    where = str(path)
    try:
        fields = _document(path)
        instructions = _text(fields, "instructions")
        raw = fields.get("sections", {})
        if not isinstance(raw, dict):
            raise DoctrineError("sections must be a mapping")
        sections: dict[str, Section] = {}
        for key, value in cast(dict[object, object], raw).items():
            where = f"{path} section {key}"
            sections[str(key)] = _section(root, value, registry)
    except DoctrineError as exc:
        raise DoctrineError(f"{where}: {exc}") from exc
    return Sidecar(path, instructions, sections)


def _condition_names(folder: Path) -> Iterable[str]:
    parse = cast(Callable[[str], dict[str, object]], conditions.parse_filename)
    for path in folder.glob("*"):
        if path.is_file() and not conditions.is_ignored(path.name):
            try:
                yield str(parse(path.name)["name"])
            except ValueError:
                continue


def _enforcement_ids(path: Path) -> Iterable[str]:
    try:
        loaded: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    rows = cast(dict[str, object], loaded).get("enforcements") if isinstance(loaded, dict) else loaded
    for row in cast(list[object], rows) if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(found := cast(dict[str, object], row).get("id"), str):
            yield found


def registered(roots: Iterable[Path]) -> frozenset[str]:
    """Every guard and enforcement a session of these layers can meet: hook modules, role guards, conditions and ids."""
    modules = [Path(conditions.__file__).parent, profile_chain.PACKAGE_ROLES / "_guards"]
    names = {path.stem for folder in modules for path in folder.glob("*.py")}
    names.update(_condition_names(PACKAGE / "conditions"))
    for root in roots:
        names.update(_condition_names(root / ".claude" / "conditions"))
        names.update(_enforcement_ids(root / "enforcements.json"))
    return frozenset(names)
