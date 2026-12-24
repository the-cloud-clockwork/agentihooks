"""Refuse a push that adds or changes a module no test names or imports, which the gate's mutation plan refuses too."""

import argparse
from pathlib import Path

from scripts.ci_mutation.scope import UNREACHED, changes_since, held_tests, unreached


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    changes = changes_since(args.root, args.base, "HEAD")
    with held_tests(args.root):
        names = unreached(args.root, changes)
    print(f"module tests: {len(names)} errors in {len(changes)} changed modules")
    for name in names:
        print(f"::error::{UNREACHED.format(path=name)}")
    return 1 if names else 0


if __name__ == "__main__":
    raise SystemExit(main())
