"""The ledger changes authors declared since the released revision, and the compare that lets only those through.

Each change is one JSON file under ``scripts/swarm_ledger/expected_changes``; a file the released revision lacks, or
holds with other content, belongs to the coming release.
"""

import argparse
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

FOLDER = Path("scripts/swarm_ledger/expected_changes")
SHOWN = ("removed", "added")
STORED = "stored"
FORM = (
    "an expected change holds reviewed_by, a list of reviewers, and removed, added or stored, lists of entries; a "
    "stored entry holds the path that differs, the order behind it and how many places it matches"
)
Entry = dict[str, Any]


def _texts(*values: object) -> bool:
    return all(isinstance(value, str) and value.strip() for value in values)


def _stored_entry(entry: object) -> bool:
    return (
        isinstance(entry, dict)
        and set(entry) == {"path", "order", "matches"}
        and _texts(entry["path"], entry["order"])
        and type(entry["matches"]) is int
        and entry["matches"] > 0
    )


def load(path: Path) -> dict[str, list[Any]]:
    change = json.loads(path.read_text(encoding="utf-8"))
    change = change if isinstance(change, dict) else {}
    lists = {key: change[key] for key in (*SHOWN, STORED) if key in change}
    reviewers = change.get("reviewed_by")
    if (
        not lists
        or set(change) != {"reviewed_by", *lists}
        or not (isinstance(reviewers, list) and reviewers and _texts(*reviewers))
        or not all(isinstance(entries, list) and entries for entries in lists.values())
        or not all(map(_stored_entry, lists.get(STORED, [])))
    ):
        raise SystemExit(f"{path}: {FORM}")
    return {"reviewed_by": reviewers, **lists}


def declared(base: Path, head: Path) -> dict[str, dict[str, list[Any]]]:
    """The changes of the coming release by file name."""
    found = {}
    for path in sorted((head / FOLDER).glob("*.json")):
        released = base / FOLDER / path.name
        if not released.is_file() or released.read_bytes() != path.read_bytes():
            found[path.name] = load(path)
    return found


def merged(changes: dict[str, dict[str, list[Any]]], key: str) -> list[Entry]:
    """One entry for each name; two files that count the same name differently are refused."""
    entries: dict[str, Entry] = {}
    for file, change in changes.items():
        for entry in change.get(key, []):
            name = json.dumps({part: value for part, value in entry.items() if part not in ("order", "matches")})
            first = entries.setdefault(name, entry)
            if first["matches"] != entry["matches"]:
                raise SystemExit(
                    f"{file}: another change since the release counts {name} differently; correct that file"
                )
    return list(entries.values())


def page_contract(changes: dict[str, dict[str, list[Any]]]) -> dict[str, list[Any]]:
    lists = {key: entries for key in SHOWN if (entries := merged(changes, key))}
    reviewers = {name for change in changes.values() if set(change) & set(lists) for name in change["reviewed_by"]}
    return {"reviewed_by": sorted(reviewers), **lists} if lists else {}


def _document(value: object) -> object:
    """The JSON an answer carries as text, else the value itself."""
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _under(path: str, key: str) -> str:
    named = json.dumps(key) if not key or "." in key or "[" in key else key
    return f"{path}.{named}" if path else named


def differences(base: object, head: object, path: str = "") -> Iterator[str]:
    """The path of every place where the two differ, list positions written as []."""
    if type(base) is type(head) and base == head and json.dumps(base) == json.dumps(head):
        return
    old, new = _document(base), _document(head)
    if isinstance(old, dict) and isinstance(new, dict):
        found = [
            place
            for key in [*old, *(key for key in new if key not in old)]
            for place in (
                differences(old[key], new[key], _under(path, key)) if key in old and key in new else [_under(path, key)]
            )
        ]
        if [key for key in old if key in new] != [key for key in new if key in old]:
            found.append(path)
    elif isinstance(old, list) and isinstance(new, list):
        found = [place for pair in zip(old, new, strict=False) for place in differences(*pair, f"{path}[]")]
        found += [f"{path}[]"] * abs(len(old) - len(new))
    else:
        found = []
    yield from found or [path]


def undeclared(base: list[Any], head: list[Any], wanted: list[Entry]) -> list[str]:
    """What keeps the head's answers from being the released ones with only the wanted changes."""
    if len(base) != len(head):
        return [f"the released replay gave {len(base)} answers and the head {len(head)}; no change can declare that"]
    made: Counter[str] = Counter(place for pair in zip(base, head, strict=True) for place in differences(*pair))
    named = {entry["path"]: entry["matches"] for entry in wanted}
    return [
        f"{path} differs in {count} places and no expected change names it"
        for path, count in made.items()
        if path not in named
    ] + [f"{path} names {count} places but {made[path]} differ" for path, count in named.items() if made[path] != count]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("page").add_argument("contract", type=Path)
    stored = commands.add_parser("stored")
    stored.add_argument("released", type=Path)
    stored.add_argument("graded", type=Path)
    args = parser.parse_args()
    changes = declared(args.base, args.head)
    if args.command == "page":
        if contract := page_contract(changes):
            args.contract.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
        wanted = [entry for key in SHOWN for entry in contract.get(key, [])]
    else:
        wanted = merged(changes, STORED)
    for entry in wanted:
        name = next(entry[part] for part in ("path", "selector", "request") if part in entry)
        print(f"::notice title=Wanted ledger change::{name}: {entry['order']}")
    if args.command == "page":
        return 0
    released, graded = (json.loads(path.read_text(encoding="utf-8")) for path in (args.released, args.graded))
    problems = undeclared(released, graded, wanted)
    print("\n".join(problems))
    return 3 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
