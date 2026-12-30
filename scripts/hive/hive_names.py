"""The name a person reads for a hive: never its id, which stays with requests and records."""

import re
from collections.abc import Mapping
from typing import Any

from scripts.events import state
from scripts.hive import auth, fold, hive_state, registry
from scripts.hive.auth import HiveError

UNNAMED = "unnamed hive"
CODED = re.compile(r"[0-9a-f]{16}")
LEADS = (" on ", " across ", ": ", "; ", ", ")


def called(client: Any, record: Mapping[str, Any]) -> str:
    """The record's name, else its member label, else UNNAMED; a name equal to the id is none, and so is a label the
    caller's login may not read."""
    own = str(record.get("name") or "")
    if own and own != record["id"]:
        return own
    try:
        label = str((auth.member(client, record["id"]) or {}).get("name") or "")
    except state.refused():
        return UNNAMED
    return label if label and label != record["id"] else UNNAMED


def by_id(client: Any) -> dict[str, str]:
    """Every registered hive's name by its id, a masters member's being its hive's; one whose record cannot be read has
    its member label or none. Empty for a login that may not read the hive index."""
    records: Any = hive_state
    names: dict[str, str] = {}
    try:
        registered: list[str] = records.index(client)
    except state.refused():
        return names
    for hive_id in registered:
        try:
            record = registry.show(client, hive_id)
        except (HiveError, *state.refused()):
            record = {"id": hive_id}
        if record:
            names[hive_id] = called(client, record)
    inside = fold.owners(client, [{"id": hive_id} for hive_id in names])
    return names | {part: names[hive] for part, hive in inside.items() if part in names}


def worded(text: str, names: Mapping[str, str]) -> str:
    """The text with each hive id replaced by its name. An id that could be a plain word, such as root, is replaced
    only where a message names a hive: after the word hive, or after one of LEADS."""
    if not names:
        return text
    ids = "|".join(re.escape(hive_id) for hive_id in sorted(names, key=len, reverse=True))

    def name(found: re.Match[str]) -> str:
        hive_id = found["id"]
        if found[0] != hive_id or CODED.fullmatch(hive_id) or text[: found.start()].endswith(LEADS):
            return names[hive_id]
        return found[0]

    return re.sub(rf"(?<![0-9A-Za-z])(?:hive )?(?P<id>{ids})(?![\w-]|\.\w)", name, text)


def worded_lines(lines: list[str], names: Mapping[str, str]) -> list[str]:
    return [worded(line, names) for line in lines]
