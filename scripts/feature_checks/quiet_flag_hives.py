"""Live checks that the flag of a quiet agent goes from the tick's machine to the gate on the hive that runs the agent,
and that its line outlives that machine, played by the installed code over a store held in memory and made up homes."""

import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SLUG, AGENT, TASK, HIVE = "probe", "engineer@abcdef-0001", "t1", "probe-hive"
MINUTE_MS = 60_000


class _Marks:
    """The hash calls the progress marks make and the sorted set calls of the raised lines, kept in this process; a
    pipeline answers its calls together."""

    def __init__(self) -> None:
        self.kept: dict[str, dict[str, str]] = {}
        self.lines: dict[str, dict[str, float]] = {}
        self.asked: list[dict[str, str]] = []

    def zadd(self, key: str, scored: dict[str, float]) -> None:
        """Keep the members with their scores."""
        self.lines.setdefault(key, {}).update(scored)

    def zremrangebyscore(self, key: str, low: float, high: str) -> None:
        """Drop the members from the low bound to the open high one."""
        end = float(high.removeprefix("("))
        self.lines[key] = {line: at for line, at in self.lines[key].items() if not low <= at < end}

    def pexpire(self, *_: object) -> None:
        """Nothing here lives long enough to lapse."""

    def zrangebyscore(self, key: str, low: float, high: float) -> list[str]:
        """Answer the members between the bounds, lowest first."""
        held = self.lines.get(key, {})
        return sorted((line for line, at in held.items() if low <= at <= high), key=held.__getitem__)

    def hset(self, key: str, field: str = "", value: object = "", mapping: dict[str, object] | None = None) -> None:
        """Keep the fields as text, as the store does."""
        given = {field: value} if mapping is None else mapping
        self.kept.setdefault(key, {}).update({name: str(held) for name, held in given.items()})

    def hdel(self, key: str, *fields: str) -> None:
        """Drop the fields."""
        for field in fields:
            self.kept.get(key, {}).pop(field, None)

    def hgetall(self, key: str) -> dict[str, str]:
        """Answer the fields and keep the answer for a pipeline."""
        self.asked.append(dict(self.kept.get(key, {})))
        return self.asked[-1]

    @contextmanager
    def pipeline(self, transaction: bool = False) -> Generator["_Marks"]:
        """Start a round of calls answered together."""
        self.asked = []
        yield self

    def execute(self) -> list[dict[str, str]]:
        """Answer the calls of the round."""
        return self.asked


def _key(*parts: str) -> str:
    """The store key of a swarm's record."""
    return ":".join(parts)


@contextmanager
def _ticked(root: Path) -> Generator[tuple[Any, int, Mock]]:
    """The store and the time of a tick, homed at ``root``/tick, that saw an agent of another hive quiet for 40 minutes
    while it held a copy of its progress file written just now, and the stand in for the work folder of its task."""
    from scripts.gates import quiet
    from scripts.hive import scope
    from scripts.swarm import idle
    from scripts.swarm.store import AgentRecord

    now = int(time.time() * 1000)
    agent = AgentRecord(AGENT, "eng", TASK, execution_id="run", hive=HIVE, started_at=now - 40 * MINUTE_MS)
    store = SimpleNamespace(redis=_Marks(), agents=Mock(return_value=[agent]), key=_key)
    rows = {TASK: {"id": TASK, "state": "claimed", "claimed_by": AGENT}}
    copied = root / "copied"
    copied.mkdir(parents=True)
    (copied / "progress.md").write_text("an old line in a new copy\n")
    with (
        patch.object(scope, "readings", return_value="own"),
        patch.object(scope, "all_readings", return_value={AGENT: "own"}),
        patch.object(idle, "waits", return_value={AGENT: None}),
        patch.object(idle, "waited_each", return_value={AGENT: 0}),
        patch.object(quiet.ledger_workspace, "folder", return_value=copied) as folder,
    ):
        quiet.quiet_pass(store, SLUG, rows, now, root / "tick")
        yield store, now, folder


def _refused(root: Path, seen_ago_ms: int) -> bool:
    """Whether the gate on the hive refuses a read of the agent the tick saw quiet, its flag copied that long ago."""
    from scripts.gates import quiet
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts

    hive = root / "hive"
    with _ticked(root) as (store, now, folder):
        folder.return_value = hive
        quiet.deliver(store.redis, SLUG, {AGENT: TASK}, now - seen_ago_ms, hive)
    flags = Verdicts(SLUG, quiet.NAME, hive)
    return not quiet.QuietClaim().decide(Call("Read"), Who(name=AGENT, swarm=SLUG), flags).allowed


def reached() -> bool:
    """Whether a flag just copied is refused on the hive and one no beat renewed for ten minutes is not."""
    with tempfile.TemporaryDirectory() as root:
        return _refused(Path(root) / "fresh", 0) and not _refused(Path(root) / "old", 10 * MINUTE_MS)


def outlived() -> bool:
    """Whether the store alone gives back the line the tick wrote to the gate log of its own home."""
    from scripts.gates import quiet

    log: Any = import_module("scripts.gates.log")
    with tempfile.TemporaryDirectory() as root, _ticked(Path(root)) as (store, now, _):
        written = log.recent(SLUG, home=Path(root) / "tick")
        return bool(written) and quiet.raised(store, SLUG, now) == written
