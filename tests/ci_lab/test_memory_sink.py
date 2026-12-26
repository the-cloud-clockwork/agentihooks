import json
import logging
from collections.abc import Callable

import pytest

from scripts.ci_lab import memory_sink
from scripts.swarm import metrics_outbox

SETTINGS = metrics_outbox.Settings("http://clickhouse.test:8123", "swarm_writer", "")
TABLE = metrics_outbox.Table("lab_shadow", (("gate", "String"),))
CREATE = TABLE.ddl()
WIDEN = TABLE.widen()
INSERT = "INSERT INTO swarm.lab_shadow FORMAT JSONEachRow"


def row(event: str, gate: str = "lint") -> dict[str, object]:
    base = dict.fromkeys(metrics_outbox.BASE_NAMES, "")
    return {**base, "event_id": event, "ledger": "ci-lab", "ts_ms": 1, "gate": gate}


def body(*rows: dict[str, object]) -> bytes:
    return "\n".join(json.dumps(found) for found in rows).encode()


def sink_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == memory_sink.__name__]


class ClickHouse:
    """The metrics outbox post the sink calls: it records each statement with its body, refuses each statement it is
    told to refuse once, and runs a hook while it receives the first insert."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *refused: str) -> None:
        self.sent: list[tuple[str, bytes]] = []
        self.refused = list(refused)
        self.during_insert: Callable[[], None] = lambda: None
        monkeypatch.setattr(metrics_outbox, "post", self.post)

    def post(self, settings: metrics_outbox.Settings, query: str, data: bytes) -> bool:
        assert settings is SETTINGS
        self.sent.append((query, data))
        refused = query in self.refused
        if refused:
            self.refused.remove(query)
        if query == INSERT:
            self.during_insert()
            self.during_insert = lambda: None
        return not refused


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_a_flush_creates_the_table_then_inserts_each_waiting_row_once(monkeypatch: pytest.MonkeyPatch) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a"), row("b", "tests")])
    assert clickhouse.sent == []
    sink.flush()
    sink.flush()
    sink.append(TABLE, [row("c")])
    sink.flush()
    assert clickhouse.sent == [
        (CREATE, b""),
        (WIDEN, b""),
        (INSERT, body(row("a"), row("b", "tests"))),
        (INSERT, body(row("c"))),
    ]


@pytest.mark.feature("lab-shadow-rows-delivered")
@pytest.mark.parametrize(("refused", "first"), [(CREATE, [CREATE]), (WIDEN, [CREATE, WIDEN])])
def test_a_refused_create_or_widen_sends_no_insert_and_the_next_flush_creates_the_table_again(
    monkeypatch: pytest.MonkeyPatch, refused: str, first: list[str]
) -> None:
    clickhouse = ClickHouse(monkeypatch, refused)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a")])
    sink.flush()
    sink.flush()
    assert [query for query, _ in clickhouse.sent] == [*first, CREATE, WIDEN, INSERT]
    assert clickhouse.sent[-1] == (INSERT, body(row("a")))


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_a_refused_insert_keeps_its_rows_for_the_next_flush_without_creating_the_table_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clickhouse = ClickHouse(monkeypatch, INSERT)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a")])
    sink.flush()
    sink.flush()
    sink.flush()
    assert clickhouse.sent == [(CREATE, b""), (WIDEN, b""), (INSERT, body(row("a"))), (INSERT, body(row("a")))]


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_a_row_appended_again_under_its_event_id_replaces_the_waiting_row(monkeypatch: pytest.MonkeyPatch) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a")])
    sink.append(TABLE, [row("a", "tests")])
    sink.flush()
    assert clickhouse.sent[2:] == [(INSERT, body(row("a", "tests")))]


@pytest.mark.feature("lab-shadow-rows-delivered")
@pytest.mark.parametrize("gate", ["tests", "lint"])
def test_a_row_replaced_while_its_insert_is_posted_waits_for_the_next_flush(
    monkeypatch: pytest.MonkeyPatch, gate: str
) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a"), row("b")])
    clickhouse.during_insert = lambda: sink.append(TABLE, [row("a", gate)])
    sink.flush()
    sink.flush()
    assert clickhouse.sent[2:] == [(INSERT, body(row("a"), row("b"))), (INSERT, body(row("a", gate)))]


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_the_first_refused_insert_ends_the_flush_and_the_next_flush_posts_every_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = metrics_outbox.Table("lab_other", (("gate", "String"),))
    clickhouse = ClickHouse(monkeypatch, INSERT)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [row("a")])
    sink.append(other, [row("b")])
    sink.flush()
    assert [query for query, _ in clickhouse.sent] == [CREATE, WIDEN, INSERT]
    sink.flush()
    assert clickhouse.sent[3:] == [
        (INSERT, body(row("a"))),
        (other.ddl(), b""),
        (other.widen(), b""),
        ("INSERT INTO swarm.lab_other FORMAT JSONEachRow", body(row("b"))),
    ]


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_past_ten_thousand_waiting_rows_a_new_event_id_is_dropped_with_a_warning_and_a_waiting_one_replaced(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    full = [row(str(number)) for number in range(10_000)]
    with caplog.at_level(logging.WARNING, logger=memory_sink.__name__):
        sink.append(TABLE, full)
        sink.append(TABLE, [row("late"), row("0", "tests"), row("later")])
        logging.getLogger("nats.aio.client").error("nats: encountered error")
    sink.flush()
    assert [(record.levelno, record.getMessage()) for record in sink_records(caplog)] == [
        (logging.WARNING, "dropped 2 lab_shadow rows past 10000 waiting")
    ]
    sent = [row("0", "tests"), *full[1:]]
    assert clickhouse.sent[2:] == [(INSERT, body(*sent[start : start + 1000])) for start in range(0, 10_000, 1000)]


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_waiting_rows_go_out_in_inserts_of_a_thousand_and_a_refused_insert_keeps_only_its_own_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    rows = [row(str(number)) for number in range(2001)]
    sink.append(TABLE, rows)
    clickhouse.during_insert = lambda: clickhouse.refused.append(INSERT)
    sink.flush()
    sink.flush()
    assert clickhouse.sent[2:] == [
        (INSERT, body(*rows[:1000])),
        (INSERT, body(*rows[1000:2000])),
        (INSERT, body(*rows[1000:2000])),
        (INSERT, body(*rows[2000:])),
    ]


@pytest.mark.feature("lab-shadow-rows-delivered")
def test_an_error_a_flush_raises_is_logged_with_its_traceback_and_raised_to_end_the_flush_thread(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clickhouse = ClickHouse(monkeypatch)
    sink = memory_sink.MemorySink(SETTINGS)
    sink.append(TABLE, [{**row("a"), "gate": object()}])
    logging.getLogger("nats.aio.client").error("nats: encountered error")
    with caplog.at_level(logging.ERROR, logger=memory_sink.__name__), pytest.raises(TypeError):
        sink.flush()
    [record] = sink_records(caplog)
    assert (record.levelno, record.getMessage()) == (
        logging.ERROR,
        "flush failed; rows stop reaching ClickHouse until a restart",
    )
    assert record.exc_info is not None and record.exc_info[0] is TypeError
    assert clickhouse.sent == []
