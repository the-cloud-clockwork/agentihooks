"""The hash fields a grade state is stored as. A closed grade leaves the test names of its test units out: a unit's key
and manifest digest cover them, and its manifest in the object store holds them."""

import json
from collections.abc import Mapping
from typing import Any

from scripts.ci_lab.expand_tests import KIND
from scripts.ci_lab.objects import FILES, ROOT

__all__ = ["NAMES", "NOTE", "UNIT_FIELD", "closed_fields", "grade_fields", "nameless"]

UNIT_FIELD = "unit:"
NOTE = f"{UNIT_FIELD}names left out"
NAMES = f"{ROOT}{KIND}/<the 64 hex digits that end the unit's key>/{FILES['manifest']}"


def grade_fields(document: Mapping[str, Any]) -> dict[str, str]:
    """Return the hash fields that store a grade state document: each top level key's JSON value, the unit refs in
    order under `units`, and each unit slot's JSON under `unit:<ref>`."""
    units = document["units"]
    fields = {key: json.dumps(value) for key, value in {**document, "units": list(units)}.items()}
    fields.update({UNIT_FIELD + ref: json.dumps(slot) for ref, slot in units.items()})
    return fields


def nameless(kind: str, manifest_digest: str) -> bool:
    """Return whether a closed grade leaves the member names of such a unit out."""
    return kind == KIND and bool(manifest_digest)


def closed_fields(document: Mapping[str, Any]) -> dict[str, str]:
    """Return the hash fields of a closed grade: those of grade_fields without the names of its test units, and, when
    it has any, a note under `NOTE`, which no reader takes for a unit, of how many units have none and where they are."""
    units = {
        ref: {**slot, "members": []} if nameless(slot["kind"], slot.get("manifest_digest", "")) else slot
        for ref, slot in document["units"].items()
    }
    fields = grade_fields({**document, "units": units})
    left_out = sum(nameless(slot["kind"], slot.get("manifest_digest", "")) for slot in units.values())
    if left_out:
        fields[NOTE] = json.dumps({"test_units_without_names": left_out, "names": NAMES})
    return fields
