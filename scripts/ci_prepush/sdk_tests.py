"""Refuse a push with a test file that loads the MCP SDK while tests are collected or outside its shared worker, by the
rule the mutation plan and the whole test run refuse it with.

It reads sources only and runs no test. A changed module that cannot load the SDK itself cannot bring it to a test, so
the tests folder is read only for one that can."""

import argparse
from pathlib import Path

from scripts.ci_mutation import scope
from scripts.collection_imports import (
    SDK_GROUP,
    heavy_import,
    imports_one_of,
    loads_heavy,
    loads_sdk_when_run,
    ungrouped_sdk_tests,
)

MARK = f"@pytest.mark.{SDK_GROUP}"


def importing(root: Path, modules: set[str]) -> set[str]:
    """Return the test files that import one of these modules, straight or through the helper files beside them."""
    texts = {path.relative_to(root): text for path, text in scope.read_tests(root).items()}
    found = set[Path]()
    while modules:
        words = [module.split(".") for module in modules]
        unread = {path: text for path, text in texts.items() if path not in found}
        near = [path for path, text in unread.items() if any(all(part in text for part in parts) for parts in words)]
        added = {path for path in near if imports_one_of(texts[path], modules)}
        found |= added
        modules = {scope.module_name(path) for path in added if not scope.is_test_file(path.name)}
    return {path.as_posix() for path in found if scope.is_test_file(path.name)}


def asked(root: Path, names: list[str]) -> list[str]:
    """Return the test files among the changed files and those that import a changed file which can load the SDK."""
    tests = {name for name in names if name.startswith("tests/") and scope.is_test_file(name)}
    others = [name for name in names if name not in tests]
    loading = {scope.module_name(Path(name)) for name in others if loads_sdk_when_run(root, (root / name).read_text())}
    return sorted(tests | importing(root, loading) if loading else tests)


def problems(root: Path, tests: list[str]) -> list[str]:
    """Return what the rule refuses in each of these test files, with the repair."""
    clean, found = set[str](), list[str]()
    for test in tests:
        name, source = test.removesuffix(".py").replace("/", "."), (root / test).read_text()
        walked = set(clean)
        if loads_heavy(root, name, walked):
            loaded = f"{heavy_import(root, name)} loads the MCP SDK while tests are collected"
            found.append(f"{test}: {loaded}; import it inside the test and mark the test with {MARK}")
        elif not loads_sdk_when_run(root, source, walked):
            clean = walked
        elif outside := ungrouped_sdk_tests(root, source):
            found.append(
                f"{test}: {', '.join(outside)} loads the MCP SDK outside its shared worker; mark it with {MARK}"
            )
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("names", nargs="+")
    root = Path.cwd()
    tests = asked(root, parser.parse_args(argv).names)
    errors = problems(root, tests)
    print(f"MCP SDK in tests: {len(tests)} files, {len(errors)} problems")
    for error in errors:
        print(f"::error::{error}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
