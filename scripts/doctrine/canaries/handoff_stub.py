"""The handoff command of a canary sandbox: the structure check of the real one, without a swarm store."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.handoff import check


def main(document: str) -> int:
    path = Path(document)
    if not path.is_file():
        print(f"no document at {document}", file=sys.stderr)
        return 1
    if found := check.problems(path.read_text(encoding="utf-8"), lambda _: True):
        print(check.refusal(found), file=sys.stderr)
        return 1
    print("handoff accepted; stop now")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
