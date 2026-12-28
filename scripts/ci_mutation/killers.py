import hashlib
import json
import secrets
import time
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import Any

import pytest


def is_direct(test: str, direct: Collection[str]) -> bool:
    """Tell whether a test node is named directly, by its parameterless id or its whole file."""
    return test.partition("[")[0] in direct or test.partition("::")[0] in direct


def _keep(path: Path, text: str) -> None:
    """Save text at path in one move, with no call into the code under mutation."""
    partial = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
    try:
        partial.write_text(text)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


class KillMemory:
    def __init__(self, folder: Path, direct: dict[str, Iterable[str]] | None = None, first: Iterable[str] = ()) -> None:
        self.folder = folder
        self.direct = {prefix: set(tests) for prefix, tests in (direct or {}).items()}
        self.first = set(first)
        self.mutant: str | None = None
        self.rank: dict[str, int] = {}

    def _path(self, mutant: str) -> Path:
        # Upload refuses some characters mangled names may hold, so the file is named by a digest.
        return self.folder / hashlib.sha256(mutant.partition("__mutmut_")[0].encode()).hexdigest()

    def _cost_path(self, mutant: str, tests: Iterable[str]) -> Path:
        key = json.dumps([mutant, sorted(set(tests))])
        return self.folder / (hashlib.sha256(key.encode()).hexdigest() + ".cost")

    @staticmethod
    def _record(path: Path) -> dict | None:
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text())
        except ValueError:
            # The cache merges every shard's copy of one record in parallel, which can leave a torn file.
            return None

    def killer(self, mutant: str) -> str | None:
        path = self._path(mutant)
        return path.read_text() if path.is_file() else None

    def cost(self, mutant: str, tests: Iterable[str]) -> float | None:
        tests = sorted(set(tests))
        record = self._record(self._cost_path(mutant, tests))
        return record["seconds"] if record and record["tests"] == sorted(tests) else None

    def spent(self, since: float) -> dict[str, float]:
        """Return the seconds each mutant's tests ran, from the records written since the given time only."""
        found: dict[str, float] = {}
        for path in self.folder.glob("*.cost"):
            record = self._record(path) if path.stat().st_mtime >= since else None
            if record and "mutant" in record:
                found[record["mutant"]] = max(found.get(record["mutant"], 0.0), record["seconds"])
        return found

    def _split_path(self, function: str) -> Path:
        return self.folder / (hashlib.sha256(function.encode()).hexdigest() + ".split")

    def keep_splits(self, splits: dict[str, dict]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        for function, split in splits.items():
            path = self._split_path(function)
            slices = [sorted(chosen) for chosen in split["slices"]]
            _keep(path, json.dumps({"head": sorted(split["head"]), "slices": slices}))

    def split(self, function: str, tests: Iterable[str]) -> dict | None:
        record = self._record(self._split_path(function))
        if record is None:
            return None
        kept = sorted([*record["head"], *(test for chosen in record["slices"] for test in chosen)])
        return record if kept == sorted(set(tests)) else None

    def order(self, mutant: str, tests: Iterable[str]) -> list[str]:
        killer = self.killer(mutant)
        direct = self.direct.get(mutant.rpartition(".")[0] + ".", set())
        return sorted(
            tests,
            key=lambda test: (
                test != killer,
                test.partition("[")[0] not in self.first,
                not is_direct(test, direct),
            ),
        )

    def prepare(self, mutant: str | None, tests: Iterable[str]) -> Iterable[str]:
        self.mutant = mutant
        if mutant is None:
            return tests
        ordered = self.order(mutant, tests)
        self.rank = {test: index for index, test in enumerate(ordered)}
        return ordered

    def wrap(self, execute_pytest: Callable[..., int]) -> Callable[..., int]:
        def execute_remembering_kills(runner: object, params: list[str], **kwargs: Any) -> int:
            mutant = self.mutant
            if mutant is not None:
                kwargs["plugins"] = [*kwargs.get("plugins", []), self]
            started = time.monotonic()
            status = execute_pytest(runner, params, **kwargs)
            if mutant is not None and status in (0, 1):
                seconds = time.monotonic() - started
                self.folder.mkdir(parents=True, exist_ok=True)
                path = self._cost_path(mutant, self.rank)
                _keep(path, json.dumps({"mutant": mutant, "tests": sorted(self.rank), "seconds": seconds}))
            return status

        return execute_remembering_kills

    # The test conftest sorts paths by folder so package conftests load; the run order is set back here.
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        items.sort(key=lambda item: self.rank.get(item.nodeid, len(self.rank)))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if not report.failed or self.mutant is None:
            return
        path = self._path(self.mutant)
        self.mutant = None
        self.folder.mkdir(parents=True, exist_ok=True)
        # Children of one run write the same function concurrently; a rename never shows a partial name.
        _keep(path, report.nodeid)
