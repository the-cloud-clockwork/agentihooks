"""Grade the files of a push on the design rules and swallowed exceptions the gate to main holds against the last release,
and on the line limits a test on dev holds.

A check that cannot run says so and lets the push through; the gate still runs it."""

import argparse
from collections.abc import Collection
from importlib.metadata import version
from pathlib import Path

from scripts import design_rules, swallowed_exceptions
from scripts.size_limits import RUFF_VERSION, GradeError

LINE_LIMITS = {"scripts/swarm/cli.py": 2850}


def _design(base: Path, head: Path, names: Collection[str]) -> list[str]:
    return design_rules.grade(base, head, names)[1]


def _swallowed(base: Path, head: Path, names: Collection[str]) -> list[str]:
    if (found := version("ruff")) != RUFF_VERSION:
        raise GradeError(f"it needs ruff {RUFF_VERSION}, found {found}")
    allowed, recorded = swallowed_exceptions.load(base), swallowed_exceptions.load(head)
    if allowed is None or recorded is None:
        raise GradeError(f"the release or the push has no {swallowed_exceptions.ALLOWLIST}")
    measured = swallowed_exceptions.measure(head)
    pushed, listed = ({unit: rules for unit, rules in tree.items() if unit in names} for tree in (measured, recorded))
    return swallowed_exceptions.grade(allowed, pushed, listed)


def _line_limits(base: Path, head: Path, names: Collection[str]) -> list[str]:
    pushed = {name: limit for name, limit in LINE_LIMITS.items() if name in names and (head / name).is_file()}
    counts = {name: len((head / name).read_text().splitlines()) for name in pushed}
    return [
        f"{name} has {counts[name]} lines and must stay below {limit}; move the addition into the module it calls"
        for name, limit in pushed.items()
        if counts[name] >= limit
    ]


CHECKS = {"design rules": _design, "swallowed exceptions": _swallowed, "line limits": _line_limits}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    refusals: list[str] = []
    for label, check in CHECKS.items():
        try:
            errors = check(args.base, args.head, frozenset(args.names))
        except (GradeError, SyntaxError, ValueError, OSError) as exc:
            print(f"{label} could not run, so only the gate holds them: {exc}")
            continue
        print(f"{label}: {len(errors)} errors in {len(args.names)} pushed files")
        for error in errors:
            print(f"::error::{error}")
        refusals += errors
    return 1 if refusals else 0


if __name__ == "__main__":
    raise SystemExit(main())
