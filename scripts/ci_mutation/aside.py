"""The tests a gate's statistics part set aside because they fail on the code as it is, before any mutant runs."""

import json
from collections.abc import Callable, Iterable
from pathlib import Path


def record(folder: Path, part: int) -> Path:
    return folder / f"aside-{part}.json"


def run_without_failing(
    run: Callable[[list[str]], int | None], failing: Callable[[], list[str]], target: Path
) -> int | None:
    """Run a statistics part again without each test it names as failing, and record those tests once it passes. A part
    that names no new failing test keeps its status."""
    aside: dict[str, str] = {}
    while status := run(sorted(aside)):
        found = {told.partition(" - ")[0]: told for told in failing()}
        if not found.keys() - aside.keys():
            return status
        aside.update(found)
    if status == 0 and aside:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(sorted(aside)) + "\n")
        told = "; ".join(told for _, told in sorted(aside.items()))
        print(f"::warning title=Failing tests set aside by the mutation statistics::{told}", flush=True)
    return status


def recorded(folder: Path) -> list[str]:
    return sorted({test for path in folder.glob("aside-*.json") for test in json.loads(path.read_text())})


def reaching(tests: Iterable[str], selected: Iterable[str]) -> list[str]:
    """Return the tests set aside that take a test from a file's selected entries. pytest deselects every test whose id
    begins with the given one, so an entry that begins with it counts as well as one that holds it."""
    entries = list(selected)
    return [test for test in tests if any(entry.startswith(test) or test.startswith(entry) for entry in entries)]


def reason(tests: Iterable[str]) -> str:
    return f"a selected test fails on the code as it is: {'; '.join(tests)}"
