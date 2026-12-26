"""Sort the lines a head lost beside red unit shards into proven losses and lines nobody can judge.

The dependency manifest of the measured base run holds, per test, the lines it ran. A lost line is proven when the base
recorded a test that ran it and none of those tests belongs to a red shard.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests.coverage_grade import Measurement, Result, statements_of
from tests.coverage_summary import NAME as SUMMARY

RanBy = dict[str, set[int]]


def shard_files(summaries: Path, reports: Path, shards: int) -> tuple[list[int], list[Path]]:
    """Return the shards without a passed summary and every summary there is, a red shard's own included."""
    passed = {n: summaries / f"executed-lines-3.12-{n}" / SUMMARY for n in range(1, shards + 1)}
    red = [n for n, path in passed.items() if not path.is_file()]
    late = [reports / f"red-executed-lines-3.12-{n}" / SUMMARY for n in red]
    return red, [path for path in [*passed.values(), *late] if path.is_file()]


def _waiting(reports: Path, shards: int, red: list[int]) -> Callable[[str], bool]:
    """Return whether a test belongs to a red shard, or to no shard's report while a red shard sent none."""
    listed = {
        n: set(json.loads(path.read_text()))
        for n in range(1, shards + 1)
        if (path := reports / f"durations-3.12-{n}" / "durations.json").is_file()
    }
    reported = set[str]().union(*listed.values())
    mine = set[str]().union(*(tests for n, tests in listed.items() if n in red))
    silent = any(n not in listed for n in red)
    return lambda test: test in mine or silent and test not in reported


def _member(text: str, key: str) -> Any:
    """Decode one member of a packed manifest; the whole one needs 1.3 GB, more than a light runner has."""
    marker = f'"{key}":'
    return json.JSONDecoder().raw_decode(text, text.index(marker) + len(marker))[0]


def _recorded(record: Path, commit: str, waiting: Callable[[str], bool], paths: set[str]) -> tuple[RanBy, RanBy]:
    """Return the lines of the paths the base's red shard tests ran and those its other tests ran."""
    ran: tuple[RanBy, RanBy] = ({path: set() for path in paths}, {path: set() for path in paths})
    text = record.read_text() if record.is_file() else ""
    if not text or _member(text, "commit") != commit:
        print(f"::warning::No per test record of base {commit} was found, so no lost line can be proven.")
        return ran
    spans = {index: span for index, span in enumerate(_member(text, "spans")) if span[0] in paths}
    for test, indexes in _member(text, "lines").items():
        chosen = ran[0] if waiting(test) else ran[1]
        for index in indexes:
            if index in spans:
                path, lines = spans[index]
                chosen[path].update(lines)
    return ran


def judge(result: Result, base: Measurement, reports: Path, record: Path, shards: int, red: list[int]) -> list[str]:
    """Keep only the proven losses in the result and return one line for each line that is not judged."""
    if not result.lost:
        return []
    by_red, by_others = _recorded(record, base.commit, _waiting(reports, shards, red), set(result.lost))
    names = ", ".join(map(str, red))
    unjudged = []
    for path, lines in sorted(result.lost.items()):
        source = base.source(path) or ""
        red_lines = set(statements_of(source, by_red[path]).values())
        proven = set(statements_of(source, by_others[path]).values()) - red_lines
        for line in sorted(set(lines) - proven):
            why = (
                f"a test of the red shards {names} ran it on base {base.commit}"
                if line in red_lines
                else f"base {base.commit} recorded no test that ran it"
            )
            unjudged.append(f"{path}:{line} not judged: {why}")
        result.lost[path] = sorted(proven.intersection(lines))
    return unjudged
