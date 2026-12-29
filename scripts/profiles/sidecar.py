"""A layer's ``doctrine.yaml``: digests, triggers, enforcement names and assets for the doctrine sections it names."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from hooks.context import guards_registry, profile_chain, tool_matcher
from hooks.doctrine import schema
from hooks.doctrine.schema import DoctrineError, Section

NAME = "doctrine.yaml"
VERSION = 1
FIELDS = schema.FIELDS
SECTION_FIELDS = schema.SECTION_FIELDS
PACKAGE = profile_chain.BUILT_IN_PROFILES / "package"


@dataclass(frozen=True)
class Sidecar:
    path: Path
    instructions: str
    sections: Mapping[str, Section]
    documents: Mapping[str, str] = field(default_factory=dict[str, str])


def _known(value: Mapping[object, object], fields: Sequence[str]) -> dict[str, object]:
    if unknown := sorted(str(key) for key in value if key not in fields):
        raise DoctrineError(f"key {unknown[0]} is unknown; known: {', '.join(fields)}")
    return cast(dict[str, object], value)


def _text(fields: Mapping[str, object], key: str) -> str:
    value = fields.get(key, "")
    if not isinstance(value, str):
        raise DoctrineError(f"{key} must be text")
    return " ".join(value.split()) if key == "digest" else value.strip()


def _section(root: Path, raw: object, registry: frozenset[str]) -> Section:
    found = schema.section(raw, root)
    for trigger in found.triggers:
        try:
            tool_matcher.parse(trigger)
        except ValueError as exc:
            raise DoctrineError(f"broken trigger: {exc}") from exc
    if unknown := [name for name in found.enforced_by if name not in registry]:
        raise DoctrineError(f"unknown enforcement {unknown[0]}")
    return found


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
        schema.parse(fields, root)
        instructions = _text(fields, "instructions")
        sections: dict[str, Section] = {}
        for key, value in schema.entries(fields, "sections").items():
            where = f"{path} section {key}"
            sections[str(key)] = _section(root, value, registry)
        where = str(path)
        documents = {name: schema.document(name, value, root).path.stem for name, value in _declared(fields)}
    except DoctrineError as exc:
        raise DoctrineError(f"{where}: {exc}") from exc
    return Sidecar(path, instructions, sections, documents)


def _declared(fields: Mapping[str, object]) -> list[tuple[str, object]]:
    return [(str(name), value) for name, value in schema.entries(fields, "documents").items()]


def registered(roots: Iterable[Path]) -> frozenset[str]:
    """Every guard and enforcement a session of these layers can meet: hook modules, role guards, conditions and ids."""
    modules = Path(guards_registry.__file__).parent.glob("*.py")
    return guards_registry.known(roots) | {path.stem for path in modules}
