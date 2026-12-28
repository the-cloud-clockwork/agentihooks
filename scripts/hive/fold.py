"""The one place that shows a hive's masters member, a member of its own to placement and the hub, inside its hive."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from scripts.events import state
from scripts.hive import auth


def owners(client: Any, hives: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The hive to show each masters member in, by the member's id, for the given hives. A member whose hive is not
    among them has no entry and shows as a hive of its own, and so does every one for a login that may not read the
    links."""
    listed = {str(hive["id"]) for hive in hives}
    try:
        parts = auth.parts(client)
    except state.refused():
        return {}
    return {part: hive for part, hive in parts.items() if hive in listed}


def titled(
    hives: Iterable[Mapping[str, Any]], inside: Mapping[str, str] | None = None
) -> Iterator[tuple[Mapping[str, Any], str, str]]:
    """Each hive record with the subject and the title a finding about it carries: a masters member's title names its
    hive and its subject starts with that hive's id."""
    listed, inside = list(hives), inside or {}
    names = {hive["id"]: hive["name"] for hive in listed}
    for hive in listed:
        if (own := inside.get(hive["id"])) is None:
            yield hive, hive["id"], f"Hive {hive['name']}"
        else:
            yield hive, f"{own}/{hive['id']}", f"The masters member {hive['name']} of hive {names[own]}"


def summed(counted: Mapping[str, Mapping[str, int]], inside: Mapping[str, str]) -> dict[str, dict[str, int]]:
    """Agent counts by hive and harness, those of each masters member added to its hive."""
    found: dict[str, Counter[str]] = {}
    for hive, counts in counted.items():
        found.setdefault(inside.get(hive, hive), Counter()).update(counts)
    return {hive: dict(counts) for hive, counts in found.items()}
