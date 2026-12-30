"""The lab scheduler's ClickHouse table sink: rows wait in memory and each flush posts them.

The scheduler's root filesystem is read only, so it cannot spool through the metrics outbox's file. `append` keeps a
table's rows under their event ids, never waits on ClickHouse, and drops a new event id once `CAP` rows of its table
wait. `flush`, which the scheduler runs every `FLUSH_S` seconds on its own thread, posts a table's create and widen
statements until both succeed once, then its waiting rows as JSONEachRow inserts of at most `metrics_outbox.BATCH`
rows, and keeps the rows of a flush that fails for the next one, logging the failure by its type. Rows still waiting
when the process ends are lost; the lab's records and the object store keep every shadow row.
"""

import json
import logging
from collections.abc import Mapping
from threading import Lock

from scripts.ci_lab import metrics
from scripts.scheduler.process_interval import Interval
from scripts.swarm import metrics_outbox

CAP = 10_000
FLUSH_S = 1.0


class MemorySink:
    """A metrics sink keeping each table's rows in memory until a flush posts them to ClickHouse."""

    def __init__(self, settings: metrics_outbox.Settings) -> None:
        self.settings = settings
        self.lock = Lock()
        self.waiting: dict[metrics_outbox.Table, dict[str, dict[str, object]]] = {}
        self.created: set[metrics_outbox.Table] = set()
        self.failed = ""

    def append(self, table: metrics_outbox.Table, rows: list[dict[str, object]]) -> None:
        """Keep each row under its event id until a flush posts it; once CAP rows of the table wait, a row with a new
        event id is dropped with a warning while a waiting one is still replaced."""
        dropped = 0
        with self.lock:
            waiting = self.waiting.setdefault(table, {})
            for row in rows:
                event = str(row["event_id"])
                if event in waiting or len(waiting) < CAP:
                    waiting[event] = row
                else:
                    dropped += 1
        if dropped:
            logging.getLogger(__name__).warning("dropped %d %s rows past %d waiting", dropped, table.name, CAP)

    def flush(self) -> None:
        """Post the waiting rows; a refused post or an error leaves them for the next flush and never raises, which
        would end the scheduler's flush interval. The failure is logged by its type alone, since a message may hold a
        credential, and once until a flush succeeds or fails in another way."""
        try:
            failed = "" if self._post_waiting() else "refused"
        except Exception as error:
            failed = type(error).__name__
        if failed and failed != self.failed:
            logging.getLogger(__name__).error("flush failed, its rows wait for the next one: %s", failed)
        self.failed = failed

    def _post_waiting(self) -> bool:
        """Post each table's waiting rows in inserts of at most `metrics_outbox.BATCH` rows once the table exists; a
        row replaced while its insert is posted waits for the next flush, and the first refused post ends the flush.
        False when a post was refused."""
        with self.lock:
            tables = [(table, list(rows.items())) for table, rows in self.waiting.items() if rows]
        for table, rows in tables:
            query = f"INSERT INTO {metrics_outbox.DATABASE}.{table.name} FORMAT JSONEachRow"
            for start in range(0, len(rows), metrics_outbox.BATCH):
                batch = rows[start : start + metrics_outbox.BATCH]
                body = "\n".join(json.dumps(row) for _, row in batch).encode()
                if not (self._created(table) and self._post(query, body)):
                    return False
                with self.lock:
                    waiting = self.waiting[table]
                    for event, row in batch:
                        if waiting.get(event) is row:
                            del waiting[event]
        return True

    def _created(self, table: metrics_outbox.Table) -> bool:
        """Whether the table exists, posting its create and widen statements until both succeed once."""
        if table not in self.created and self._post(table.ddl(), b"") and self._post(table.widen(), b""):
            self.created.add(table)
        return table in self.created

    def _post(self, query: str, body: bytes) -> bool:
        """Post one statement with its body to ClickHouse; False when it is refused or cannot be reached."""
        return metrics_outbox.post(self.settings, query, body)  # pyright: ignore[reportUnknownMemberType]


class _Unshipped(metrics.Sink):
    """The table sink of the scheduler's shadow recorder when the environment names no metrics writer: lab_shadow
    table rows are dropped while each shadow row still lands in the lab's records and the object store."""

    def append(self, table: metrics_outbox.Table, rows: list[dict[str, object]]) -> None:
        """Drop the rows."""


def opened(environ: Mapping[str, str]) -> metrics.Sink:
    """Return the table sink of the scheduler's shadow recorder: a memory sink posting to the ClickHouse metrics writer
    the environment names, flushed every `FLUSH_S` seconds on its own interval thread, or one dropping the rows when
    the environment names no writer."""
    found = metrics_outbox.settings(environ)  # pyright: ignore[reportUnknownMemberType]
    if found is None:
        return _Unshipped()
    sink = MemorySink(found)
    Interval(sink.flush, every=FLUSH_S).start()
    return sink
