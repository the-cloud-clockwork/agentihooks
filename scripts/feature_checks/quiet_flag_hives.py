"""Live check that the flag of a quiet agent goes from the tick's machine to the gate on the hive that runs the agent,
played by the installed code over marks held in memory and two made up homes."""

import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG, AGENT, TASK, HIVE = "probe", "engineer@abcdef-0001", "t1", "probe-hive"
MINUTE_MS = 60_000


class _Marks:
    """The hash calls the progress marks make, kept in this process; a pipeline answers its calls together."""

    def __init__(self) -> None:
        self.kept: dict[str, dict[str, str]] = {}
        self.asked: list[dict[str, str]] = []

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
    def pipeline(self, transaction: bool = False) -> Iterator["_Marks"]:
        """Start a round of calls answered together."""
        self.asked = []
        yield self

    def execute(self) -> list[dict[str, str]]:
        """Answer the calls of the round."""
        return self.asked


def _refused(root: Path, seen_ago_ms: int) -> bool:
    """Whether the gate on the hive refuses a read of an agent quiet for 40 minutes, its flag copied that long ago,
    while the tick's machine holds a copy of its progress file written just now."""
    from scripts.gates import quiet
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts
    from scripts.hive import scope
    from scripts.swarm import idle
    from scripts.swarm.store import AgentRecord

    now = int(time.time() * 1000)
    marks: Any = _Marks()
    agent = AgentRecord(AGENT, "eng", TASK, execution_id="run", hive=HIVE, started_at=now - 40 * MINUTE_MS)
    store = SimpleNamespace(redis=marks, agents=lambda slug: [agent])  # pyright: ignore[reportUnknownLambdaType]
    rows = {TASK: {"id": TASK, "state": "claimed", "claimed_by": AGENT}}
    copied, hive = root / "copied", root / "hive"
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
        folder.return_value = hive
        quiet.deliver(marks, SLUG, {AGENT: TASK}, now - seen_ago_ms, hive)
    flags = Verdicts(SLUG, quiet.NAME, hive)
    return not quiet.QuietClaim().decide(Call("Read"), Who(name=AGENT, swarm=SLUG), flags).allowed


def reached() -> bool:
    """Whether a flag just copied is refused on the hive and one no beat renewed for ten minutes is not."""
    with tempfile.TemporaryDirectory() as root:
        return _refused(Path(root) / "fresh", 0) and not _refused(Path(root) / "old", 10 * MINUTE_MS)
