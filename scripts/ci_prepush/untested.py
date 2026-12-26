"""Refuse a push that adds a module no test reaches, by the rule the mutation plan of the gate refuses it with.

It compares names and imports only and runs no test."""

import argparse
from pathlib import Path
from unicodedata import normalize

from scripts.ci_mutation import scope


def reaching(root: Path, source: Path, texts: dict[Path, str]) -> list[str]:
    """Name test modules among texts that reach source, or none when the whole of texts holds none.

    A file that reaches source itself holds the last part of its module name or is named after it. Only helpers among
    those files can lead further, so without one the other texts are never split into words."""
    word = scope.module_name(source).rpartition(".")[2]
    near = {
        path: text
        for path, text in texts.items()
        if word in text or word in normalize("NFKC", text) or path.name == f"test_{source.stem}.py"
    }
    with scope.held_tests(root, near):
        tests = scope.select_tests(root, source, helpers=False)
    if tests or all(scope.is_test_file(path.name) for path in near):
        return tests
    with scope.held_tests(root, texts):
        return scope.select_tests(root, source)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("names", nargs="+")
    args = parser.parse_args(argv)
    root = Path.cwd()
    mutated = scope.changes_since(root, args.base, "HEAD", args.names)
    added = [name for name in args.names if name in mutated]
    texts = scope.read_tests(root)
    refusals = [scope.untested(root, name, reaching(root, Path(name), texts)) for name in added]
    errors = [refusal for refusal in refusals if refusal]
    print(f"untested modules: {len(errors)} errors in {len(added)} added files")
    for error in errors:
        print(f"::error::{error}; add a test module named after it or importing it")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
