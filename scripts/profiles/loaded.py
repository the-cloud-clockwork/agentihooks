import argparse
import json
import sys

from hooks.context.instructions_loaded import log_path


def totals(session: str) -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}
    path = log_path()
    if not path.is_file():
        return found
    with path.open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row["session"] != session:
                continue
            files, chars = found.get(row["reason"], (0, 0))
            found[row["reason"]] = (files + 1, chars + (row["chars"] or 0))
    return found


def main(args: argparse.Namespace) -> int:
    try:
        counts = totals(args.session)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("Reason\tFiles\tChars")
    for reason, (files, chars) in sorted(counts.items()):
        print(f"{reason}\t{files}\t{chars}")
    return 0
