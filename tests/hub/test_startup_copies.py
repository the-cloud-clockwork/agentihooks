from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.inbox.seats import SeatMemory
from scripts.swarm import readiness
from scripts.swarm.store import RedisStore
from tests.hub.test_runner import ReadLedger, _copied_hub
from tests.hub.test_runner import hive as hive


@pytest.mark.feature("hub-ledger-copies-before-claims")
@pytest.mark.parametrize(
    ("failed", "expected"),
    [
        ("", "copies_gate=2/10ms copies_notes=2/14ms copies_history=2/22ms"),
        ("gate", "copies_gate=2/7ms copies_notes=1/7ms copies_history=1/11ms"),
        ("notes", "copies_gate=2/10ms copies_notes=2/14ms copies_history=1/11ms"),
        ("history", "copies_gate=2/10ms copies_notes=2/14ms copies_history=2/22ms"),
    ],
)
def test_ready_reports_attempted_copy_groups_without_changing_reads(
    monkeypatch: pytest.MonkeyPatch,
    hive: Any,
    capsys: pytest.CaptureFixture[str],
    failed: str,
    expected: str,
) -> None:
    clock = [0]
    reads: list[tuple[str, str]] = []
    durations = {"gate": 2, "rows": 3, "notes": 7, "history": 11}

    def read(kind: str, slug: str) -> None:
        reads.append((kind, slug))
        clock[0] += durations[kind] * 1_000_000
        if slug == "one" and kind == failed:
            raise SystemExit("read refused")

    class TimedLedger(ReadLedger):
        def focus_verdicts(self, slug: str, target: str) -> None:
            read("gate", slug)

        def tasks_where(self, slug: str, **filters: Any) -> list[dict[str, Any]]:
            read("rows", slug)
            return []

    monkeypatch.setattr(admission, "time", SimpleNamespace(monotonic_ns=lambda: clock[0]))
    monkeypatch.setattr(SeatMemory, "scoped", lambda memory, slug, seat: read("notes", slug))
    monkeypatch.setattr(RedisStore, "earlier_lives", lambda store, slug, task: read("history", slug))
    _copied_hub(monkeypatch, hive, TimedLedger())
    first = ["gate", "rows", "notes", "history"]
    if failed:
        first = first[: first.index(failed) + 1]
    assert reads == [(kind, "one") for kind in first] + [(kind, "two") for kind in ("gate", "rows", "notes", "history")]
    ready = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub: ready ")]
    assert len(ready) == 1
    assert ready[0].endswith(expected)


@pytest.mark.feature("hub-ledger-copies-before-claims")
@pytest.mark.parametrize("refused", [False, True])
def test_ready_reports_zero_copy_groups_without_an_events_swarm(
    monkeypatch: pytest.MonkeyPatch,
    hive: Any,
    capsys: pytest.CaptureFixture[str],
    refused: bool,
) -> None:
    def slugs(source: readiness.Source) -> list[str]:
        if refused:
            raise SystemExit("index refused")
        return []

    monkeypatch.setattr(readiness.Source, "slugs", slugs)
    assert _copied_hub(monkeypatch, hive, ReadLedger()) == []
    said = capsys.readouterr().err
    ready = [line for line in said.splitlines() if line.startswith("hub: ready ")]
    assert len(ready) == 1
    assert ready[0].endswith("copies_gate=0/0ms copies_notes=0/0ms copies_history=0/0ms")
    assert ("hub: ledger copies not read: SystemExit: index refused" in said) == refused
