"""Throwaway: names every transaction, watched read, script or single command that uses keys of both families."""

import collections
import json
import os
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

FOLDER = Path(__file__).resolve().parents[1] / ".family-probe"
LOGIN, SWARM = "login", "swarm"


def _text(value: Any) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else str(value)


def _families(args: Any) -> set[str]:
    from scripts.swarm.keyspace import ROOT

    found: set[str] = set()
    for arg in args:
        if isinstance(arg, str | bytes):
            head = _text(arg).split(":", 1)[0] if ":" in _text(arg)[:80] else ""
            found |= {LOGIN} if head == f"{ROOT}-hive" else {SWARM} if head == ROOT else set()
    return found


def _write(row: dict[str, Any]) -> None:
    FOLDER.mkdir(exist_ok=True)
    with (FOLDER / str(os.getpid())).open("a") as log:
        log.write(json.dumps(row) + "\n")


def _note(kind: str, families: set[str], commands: list[str]) -> None:
    if LOGIN not in families:
        return
    frames = [
        f"{Path(frame.filename).relative_to(FOLDER.parent)}:{frame.lineno}"
        for frame in traceback.extract_stack()
        if frame.filename.startswith(f"{FOLDER.parent}/") and "family_probe" not in frame.filename
    ]
    own = [frame for frame in frames if not frame.startswith("tests/")][-3:]
    test = os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" ")[0]
    kind = f"MIXED {kind}" if len(families) == 2 else f"login only {kind}"
    _write({"site": f"{kind} {'+'.join(commands[:4])} at {' < '.join(reversed(own))}", "test": test})


def _patch() -> None:
    from redis.client import Pipeline, Redis

    if hasattr(Pipeline, "_family_execute"):
        return
    execute, immediate, reset, single = (
        Pipeline.execute, Pipeline.immediate_execute_command, Pipeline.reset, Redis.execute_command
    )  # fmt: skip

    def executed(self: Any, *args: Any, **options: Any) -> Any:
        stack = [command for command, _ in self.command_stack]
        families = _families(arg for command in stack for arg in command) | self.__dict__.get("_family_seen", set())
        if stack:
            whole = self.transaction or self.explicit_transaction or self.watching
            _note("transaction" if whole else "batch", families, [_text(command[0]) for command in stack])
        return execute(self, *args, **options)

    def noted(self: Any, *args: Any, **options: Any) -> Any:
        seen = self.__dict__.setdefault("_family_seen", set())
        seen |= _families(args[1:])
        _note("watched read", seen, [_text(args[0])])
        return immediate(self, *args, **options)

    def cleared(self: Any) -> None:
        self.__dict__.pop("_family_seen", None)
        reset(self)

    def one(self: Any, *args: Any, **options: Any) -> Any:
        if not isinstance(self, Pipeline):
            _note("command", _families(args[1:]), [_text(args[0]).split(" ")[0]])
        return single(self, *args, **options)

    setattr(Pipeline, "_family_execute", execute)  # noqa: B010
    Pipeline.execute, Pipeline.immediate_execute_command, Pipeline.reset = executed, noted, cleared
    Redis.execute_command = one


@pytest.fixture(autouse=True)
def family_probe() -> Iterator[None]:
    _patch()
    yield


def pytest_terminal_summary(terminalreporter: Any) -> None:
    rows: dict[str, collections.Counter[str]] = {}
    for path in FOLDER.glob("*") if FOLDER.exists() else ():
        for line in path.read_text().splitlines():
            row = json.loads(line)
            rows.setdefault(row["site"], collections.Counter())[row["test"]] += 1
    mixed = {site: tests for site, tests in rows.items() if site.startswith("MIXED")}
    for site, tests in sorted(mixed.items()):
        terminalreporter.write_line(f"FAMILYPROBE {sum(tests.values())} {site} || {' ; '.join([*tests][:4])}")
    kinds = collections.Counter(site.split(" at ")[0].rsplit(" ", 1)[0] for site in rows)
    terminalreporter.write_line(
        f"FAMILYPROBE done, {len(rows)} sites with a login key, {len(mixed)} mixed, {dict(kinds)}"
    )
