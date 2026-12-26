from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

from scripts.swarm import metrics_outbox

pytestmark = pytest.mark.unit

NOW = 1_800_000_000_000
PATH = {"plan": "plans/a", "phase": "phases/p", "slice": "slices/s", "task": "tasks/t"}


class Ledger:
    def __init__(self):
        self.doc = {
            "plans": [{"id": "a"}],
            "phases": [{"id": "p", "plan": "plans/a"}],
            "slices": [{"id": "s", "phase": "phases/p"}],
            "tasks": [{"id": "t", "phase": "p", "slice": "slices/s", "state": "open", "lane": "eng"}],
            "priorities": [],
            "time_left_minutes": 12,
            "_meta": {"rev": 0, "events": []},
        }
        self.nodes = [
            {"node": "plans/a", "kind": "plan", "parent": None, "depth": 0, "state": "open"},
            {"node": "phases/p", "kind": "phase", "parent": "plans/a", "depth": 1, "state": "building"},
            {"node": "slices/s", "kind": "slice", "parent": "phases/p", "depth": 2, "state": "open"},
            {"node": "tasks/t", "kind": "task", "parent": "slices/s", "depth": 3, "state": "open"},
        ]
        self.calls = []

    def state(self, slug):
        self.calls.append(("state", slug))
        return deepcopy(self.doc)

    def hierarchy(self, slug):
        self.calls.append(("hierarchy", slug))
        return deepcopy(self.nodes)

    def ack_events(self, slug, revision):
        self.calls.append(("ack", slug, revision))

    def move(self, state, revision, at):
        self.doc["tasks"][0]["state"] = state
        self.nodes[-1]["state"] = state
        self.doc["_meta"]["rev"] = revision
        self.doc["_meta"]["events"].append(
            {"rev": revision, "at": at, "by": "worker", "kind": f"task {state}", "target": "tasks/t"}
        )


def read(box, table):
    return sorted(box.recent(table, NOW + 1000), key=lambda row: row["ts_ms"])


@pytest.fixture
def box(tmp_path):
    box = metrics_outbox.Outbox(tmp_path / "outbox.sqlite", metrics_outbox.Settings("http://sink", "", ""))
    yield box
    box.close()


def test_identical_events_in_one_revision_each_survive_replay(box):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    for state in ("claimed", "open", "claimed"):
        ledger.move(state, 5, NOW)
    metrics_ledger.record(box, "example", NOW, ledger)
    metrics_ledger.record(box, "example", NOW + 1, ledger)
    rows = read(box, "ledger_events")
    assert len(rows) == 3
    assert [row["state"] for row in rows] == ["claimed", "open", "claimed"]
    assert len({row["event_id"] for row in rows}) == 3
    assert all(row["revision"] == 5 and row["catch_up"] == 1 for row in rows)


def test_a_stored_event_without_a_revision_is_reported_and_the_pass_finishes(box, caplog):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    ledger.move("claimed", 5, NOW)
    ledger.move("open", 6, NOW + 1)
    ledger.doc["_meta"]["events"].insert(0, {"at": NOW, "by": "old", "kind": "added", "target": "tasks/bad"})
    ledger.doc["_meta"]["events_ack"] = 0
    metrics_ledger.record(box, "example", NOW + 1, ledger)
    rows = read(box, "ledger_events")
    assert [row["revision"] for row in rows] == [5, 6]
    assert [row["state"] for row in rows] == ["claimed", "open"]
    assert read(box, "ledger_snapshots")
    assert ledger.calls == [("state", "example"), ("ack", "example", 6)]
    logged = [record for record in caplog.records if record.name == "scripts.swarm.metrics_ledger"]
    assert [(record.levelname, record.getMessage()) for record in logged] == [
        ("WARNING", "ledger example event 0 has no revision; skipped")
    ]
    metrics_ledger.record(box, "example", NOW + 2, ledger)
    assert len(read(box, "ledger_events")) == 2


def test_a_failed_checkpoint_rolls_back_rows_and_retry_records_one_gap(box, monkeypatch):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    ledger.move("claimed", 1, NOW)
    metrics_ledger.record(box, "example", NOW, ledger)
    ledger.doc["_meta"]["events"] = []
    ledger.doc["_meta"]["events_trimmed"] = 7
    ledger.move("pr", 8, NOW + 1)
    append = box.append_many

    def interrupted(batches, checkpoint):
        def failed(connection):
            checkpoint(connection)
            raise OSError("interrupted before checkpoint commit")

        append(batches, failed)

    monkeypatch.setattr(box, "append_many", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        metrics_ledger.record(box, "example", NOW + 2, ledger)
    assert len(read(box, "ledger_events")) == 1
    monkeypatch.setattr(box, "append_many", append)
    metrics_ledger.record(box, "example", NOW + 3, ledger)
    gaps = [row for row in read(box, "ledger_events") if row["kind"] == "history gap"]
    assert len(gaps) == 1
    assert gaps[0]["event_id"] == "gap:example:2:7"
    assert gaps[0]["first_missed"] == 2 and gaps[0]["last_missed"] == 7
    assert gaps[0]["ts_ms"] == NOW + 3 and gaps[0]["catch_up"] == 0
    assert len(read(box, "ledger_events")) == 3


def test_revisions_without_events_after_the_cursor_are_no_gap(box):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    ledger.doc["_meta"]["rev"] = 3
    metrics_ledger.record(box, "example", NOW, ledger)
    ledger.move("claimed", 6, NOW + 1)
    metrics_ledger.record(box, "example", NOW + 2, ledger)
    rows = read(box, "ledger_events")
    assert [row["kind"] for row in rows] == ["task claimed"]
    assert ledger.calls[-1] == ("ack", "example", 6)


def test_snapshot_hierarchy_counts_and_lanes_use_the_same_document(box, monkeypatch):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    state = ledger.state

    def state_then_write(slug):
        doc = state(slug)
        ledger.doc["tasks"].append({"id": "new", "phase": "p", "lane": "ci", "state": "open"})
        ledger.nodes.append({"node": "tasks/new", "parent": "phases/p", "kind": "task", "state": "open", "depth": 2})
        return doc

    monkeypatch.setattr(ledger, "state", state_then_write)
    metrics_ledger.record(box, "example", NOW, ledger)
    rows = read(box, "ledger_snapshots")
    counts = [row for row in rows if row["measure"] == "tasks" and row["item"] == "" and row["state"] == "open"]
    assert next(row["value"] for row in counts if row["lane"] == "") == 1.0
    assert next(row["value"] for row in counts if row["lane"] == "eng") == 1.0
    assert next(row["value"] for row in counts if row["lane"] == "ci") == 0.0
    assert not any(row["task"] == "tasks/new" for row in rows)


def test_four_task_states_become_distinct_rows_with_the_hierarchy_path(tmp_path):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    path = tmp_path / "outbox.sqlite"
    box = metrics_outbox.Outbox(path, metrics_outbox.Settings("http://sink", "", ""), send=lambda *args: False)
    try:
        for revision, state in enumerate(("open", "claimed", "pr", "done"), 1):
            ledger.move(state, revision, NOW + revision)
            metrics_ledger.record(box, "example", NOW + revision, ledger)
        metrics_ledger.record(box, "example", NOW + 5, ledger)
        rows = read(box, "ledger_events")
        assert len(rows) == 4
        assert [row["state"] for row in rows] == ["open", "claimed", "pr", "done"]
        assert [row["ts_ms"] for row in rows] == [NOW + n for n in range(1, 5)]
        assert [row["revision"] for row in rows] == [1, 2, 3, 4]
        assert all({key: row[key] for key in PATH} == PATH for row in rows)
        assert all(row["ledger"] == "example" and row["target"] == "tasks/t" and row["lane"] == "eng" for row in rows)
        assert len({row["event_id"] for row in rows}) == 4
    finally:
        box.close()
    box = metrics_outbox.Outbox(path, metrics_outbox.Settings("http://sink", "", ""))
    try:
        metrics_ledger.record(box, "example", NOW + 6, ledger)
        assert read(box, "ledger_events") == rows
    finally:
        box.close()


@pytest.mark.feature("metrics-spool-bounds-unshipped-ledger-snapshots")
def test_snapshot_after_a_phase_tick_shows_counts_priorities_time_left_and_freezes(tmp_path):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    path = tmp_path / "outbox.sqlite"
    box = metrics_outbox.Outbox(path, metrics_outbox.Settings("http://sink", "", ""))
    try:
        metrics_ledger.record(box, "example", NOW, ledger)
        first = read(box, "ledger_snapshots")
        assert first
        ledger.move("done", 1, NOW + 299_999)
        ledger.doc["phases"][0]["done"] = True
        ledger.nodes[1]["state"] = "done"
        ledger.doc["time_left_minutes"] = 0
        ledger.doc["priorities"] = [{"id": "urgent", "item": "tasks/t", "at": NOW + 240_000}]
        ledger.doc["freezes"] = [
            {"verb": "focus", "target": "plans/a", "author": "operator", "time": NOW, "reason": "finish this plan"},
            {"verb": "freeze", "target": "tasks/t", "author": "operator", "time": NOW, "reason": "stored earlier"},
            {"verb": "focus", "target": "lane:eng", "author": "operator", "time": NOW, "reason": "finish this lane"},
        ]
        metrics_ledger.record(box, "example", NOW + 299_999, ledger)
        assert read(box, "ledger_snapshots") == first
        metrics_ledger.record(box, "example", NOW + 300_000, ledger)
        rows = [row for row in read(box, "ledger_snapshots") if row["ts_ms"] == NOW + 300_000]
        counts = [row for row in rows if row["measure"] == "tasks" and row["lane"] == "eng"]
        for key, node in (("plan", "plans/a"), ("phase", "phases/p"), ("slice", "slices/s")):
            group = [row for row in counts if row["item"] == node]
            assert next(row["value"] for row in group if row["state"] == "done") == 1.0
            assert next(row["value"] for row in group if row["state"] == "open") == 0.0
            assert all(row[key] == node for row in group)
        phase = next(row for row in rows if row["measure"] == "nodes" and row["item"] == "phases/p")
        assert phase["state"] == "done" and phase["plan"] == "plans/a" and phase["value"] == 1.0
        priority = next(row for row in rows if row["measure"] == "priority")
        assert priority["item"] == "tasks/t" and priority["value"] == 60.0
        assert {key: priority[key] for key in PATH} == PATH
        assert next(row["value"] for row in rows if row["measure"] == "time_left") == 0.0
        freezes = [row for row in rows if row["measure"] == "freeze"]
        assert {(row["item"], row["state"]) for row in freezes} == {("plans/a", "focus"), ("lane:eng", "focus")}
        assert all(row["value"] == 1.0 for row in freezes)
        assert len({row["event_id"] for row in rows}) == len(rows)
        assert all(row["ledger"] == "example" for row in rows)
    finally:
        box.close()
    box = metrics_outbox.Outbox(path, metrics_outbox.Settings("http://sink", "", ""))
    try:
        metrics_ledger.record(box, "example", NOW + 300_001, ledger)
        assert [row for row in read(box, "ledger_snapshots") if row["ts_ms"] == NOW + 300_000] == rows
        metrics_ledger.record(box, "example", NOW + 600_000, ledger)
        assert any(row["ts_ms"] == NOW + 600_000 for row in read(box, "ledger_snapshots"))
    finally:
        box.close()


def test_tick_document_records_and_acknowledges_its_revision_without_another_read(box):
    from scripts.swarm import metrics_ledger

    ledger = Ledger()
    ledger.move("claimed", 1, NOW)
    document = ledger.state("example")
    ledger.move("done", 2, NOW + 1)
    ledger.calls.clear()

    metrics_ledger.record(box, "example", NOW, ledger, document)

    assert [(row["state"], row["revision"]) for row in read(box, "ledger_events")] == [("claimed", 1)]
    assert ledger.calls == [("ack", "example", 1)]

    metrics_ledger.record(box, "example", NOW + 1, ledger)

    assert [(row["state"], row["revision"]) for row in read(box, "ledger_events")] == [("claimed", 1), ("done", 2)]
    assert ledger.calls[-1] == ("ack", "example", 2)


class Sink:
    def __init__(self) -> None:
        self.up = True

    def send(self, sink: metrics_outbox.Settings | None, query: str, body: bytes) -> bool:
        return self.up


def snapshot_times(box: metrics_outbox.Outbox) -> list[int]:
    return sorted({row["ts_ms"] for row in read(box, "ledger_snapshots")})


def record_cycle(box: metrics_outbox.Outbox, cycle: int, ledger: Ledger) -> int:
    from scripts.swarm import metrics_ledger
    from scripts.swarm.ledger_client import LedgerClient

    at = NOW + cycle * metrics_ledger.SNAPSHOT_MS
    metrics_ledger.record(box, "example", at, cast("LedgerClient", ledger))
    return at


@pytest.mark.feature("metrics-spool-drops-shipped-ledger-snapshots")
def test_shipped_ledger_events_and_only_the_newest_unshipped_snapshot_survive_the_next_record(tmp_path: Path) -> None:
    ledger, sink = Ledger(), Sink()
    ledger.move("claimed", 1, NOW)
    box = metrics_outbox.Outbox(tmp_path / "outbox.sqlite", metrics_outbox.Settings("http://sink", "", ""), sink.send)
    try:
        box.flush(record_cycle(box, 0, ledger))
        sink.up = False
        kept = [record_cycle(box, cycle, ledger) for cycle in (1, 2)]
        box.flush(kept[-1])
        assert [(row["state"], row["revision"]) for row in read(box, "ledger_events")] == [("claimed", 1)]
        assert snapshot_times(box) == kept[-1:]
    finally:
        box.close()


@pytest.mark.feature("metrics-spool-drops-shipped-ledger-snapshots")
def test_the_spool_keeps_only_the_newest_snapshot_cycle_once_earlier_ones_shipped(tmp_path: Path) -> None:
    ledger, sink = Ledger(), Sink()
    box = metrics_outbox.Outbox(tmp_path / "outbox.sqlite", metrics_outbox.Settings("http://sink", "", ""), sink.send)
    try:
        for cycle in range(4):
            at = record_cycle(box, cycle, ledger)
            assert snapshot_times(box) == [at]
            box.flush(at)
    finally:
        box.close()


class OneInsertSink:
    def __init__(self) -> None:
        self.inserts = 0

    def send(self, sink: metrics_outbox.Settings | None, query: str, body: bytes) -> bool:
        if not query.startswith("INSERT"):
            return True
        self.inserts -= 1
        return self.inserts >= 0


def unshipped_snapshot_rows(box: metrics_outbox.Outbox) -> int:
    return box.db.execute("SELECT count(*) FROM spool WHERE tbl = 'ledger_snapshots' AND shipped = 0").fetchone()[0]


@pytest.mark.feature("metrics-spool-bounds-unshipped-ledger-snapshots")
def test_unshipped_snapshot_rows_stay_within_one_snapshot_when_the_sink_takes_less_than_a_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metrics_outbox, "BATCH", 2)
    ledger, sink = Ledger(), OneInsertSink()
    box = metrics_outbox.Outbox(tmp_path / "outbox.sqlite", metrics_outbox.Settings("http://sink", "", ""), sink.send)
    try:
        for cycle in (0, 1):
            at = record_cycle(box, cycle, ledger)
            snapshot = len([row for row in read(box, "ledger_snapshots") if row["ts_ms"] == at])
            sink.inserts = 1
            shipped = box.flush(at)
            assert 0 < shipped < snapshot
            assert unshipped_snapshot_rows(box) == snapshot - shipped
    finally:
        box.close()


@pytest.mark.feature("metrics-spool-bounds-unshipped-ledger-snapshots")
def test_a_newer_snapshot_of_one_ledger_keeps_another_ledgers_unshipped_snapshot(tmp_path: Path) -> None:
    from scripts.swarm import metrics_ledger
    from scripts.swarm.ledger_client import LedgerClient

    sink = Sink()
    sink.up = False
    box = metrics_outbox.Outbox(tmp_path / "outbox.sqlite", metrics_outbox.Settings("http://sink", "", ""), sink.send)
    try:
        metrics_ledger.record(box, "example-doctor", NOW, cast("LedgerClient", Ledger()))
        later = record_cycle(box, 1, Ledger())
        box.flush(later)
        kept = {(row["ledger"], row["ts_ms"]) for row in read(box, "ledger_snapshots")}
        assert kept == {("example-doctor", NOW), ("example", later)}
    finally:
        box.close()
