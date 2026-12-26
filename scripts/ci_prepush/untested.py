"""Refuse a push that adds a module no test reaches, by the rule the mutation plan of the gate refuses it with.

It compares names and imports only and runs no test."""

import argparse
from pathlib import Path

from scripts.ci_mutation import scope


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    root = Path.cwd()
    mutated = scope.changes_since(root, args.base, "HEAD", args.names)
    added = [name for name in args.names if name in mutated]
    texts = scope.read_tests(root) if added else {}
    refusals = [scope.untested(root, name, scope.any_reaching_tests(root, Path(name), texts)) for name in added]
    errors = [refusal for refusal in refusals if refusal]
    print(f"untested modules: {len(errors)} errors in {len(added)} added files")
    for error in errors:
        print(f"::error::{error}; add a test module named after it or importing it")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
