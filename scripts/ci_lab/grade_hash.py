"""The hash fields a grade state is stored as. A closed grade leaves the test names of its test units out: a unit's key
and manifest digest cover them, and its manifest in the object store holds them."""

import json
from collections.abc import Mapping
from typing import Any

from scripts.ci_lab.expand_tests import KIND
from scripts.ci_lab.objects import FILES, ROOT

__all__ = [
    "NAMES",
    "NOTE",
    "UNIT_FIELD",
    "StoredGrade",
    "closed_fields",
    "grade_document",
    "grade_fields",
    "nameless",
]

UNIT_FIELD = "unit:"
NOTE = f"{UNIT_FIELD}names left out"
NAMES = f"{ROOT}{KIND}/<the 64 hex digits that end the unit's key>/{FILES['manifest']}"
StoredGrade = str | bytes | Mapping[str, str]


def grade_document(stored: StoredGrade) -> dict[str, Any]:
    """Return the state document a stored grade holds: a JSON string written whole, or the hash fields of grade_fields
    with the units in the order the `units` field names, whatever order the hash returns its fields in."""
    if isinstance(stored, str | bytes):
        return json.loads(stored)
    document = {key: json.loads(value) for key, value in stored.items() if not key.startswith(UNIT_FIELD)}
    document["units"] = {ref: json.loads(stored[UNIT_FIELD + ref]) for ref in document["units"]}
    return document


def grade_fields(document: Mapping[str, Any]) -> dict[str, str]:
    """Return the hash fields that store a grade state document: each top level key's JSON value, the unit refs in
    order under `units`, and each unit slot's JSON under `unit:<ref>`."""
    units: Mapping[str, Any] = document["units"]
    fields = {key: json.dumps(value) for key, value in {**document, "units": list(units)}.items()}
    fields.update({UNIT_FIELD + ref: json.dumps(slot) for ref, slot in units.items()})
    return fields


def nameless(kind: str, manifest_digest: str | None) -> bool:
    """Return whether a closed grade leaves the member names of such a unit out."""
    return kind == KIND and bool(manifest_digest)


def closed_fields(document: Mapping[str, Any]) -> dict[str, str]:
    """Return the hash fields of a closed grade: those of grade_fields without the names of its test units, and, when
    it has any, a note under `NOTE`, which no reader takes for a unit, of how many units have none and where they are."""
    slots: Mapping[str, Mapping[str, Any]] = document["units"]
    left_out = {ref for ref, slot in slots.items() if nameless(slot["kind"], slot.get("manifest_digest"))}
    units: dict[str, Mapping[str, Any]] = {
        ref: {**slot, "members": []} if ref in left_out else slot for ref, slot in slots.items()
    }
    fields = grade_fields({**document, "units": units})
    if left_out:
        fields[NOTE] = json.dumps({"test_units_without_names": len(left_out), "names": NAMES})
    return fields
