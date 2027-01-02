import os
import threading
import time
import uuid
from contextlib import closing
from typing import Any

import psycopg2
import pytest

from scripts.swarm_ledger import ledger, lock_timing, request_metrics, write_parts
from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_hierarchy_reads import STATE

URL = os.environ.get("LEDGER_TEST_POSTGRES_URL", "")
PATIENCE = 30

pytestmark = pytest.mark.skipif(not URL, reason="the Ledger writer lock workflow sets LEDGER_TEST_POSTGRES_URL")


def alive(pid):
    with closing(psycopg2.connect(URL)) as watcher, watcher.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE pid = %s", (pid,))
        return cursor.fetchone()[0]


def test_the_server_ends_an_idle_writer_lock_holder_and_the_waiting_writer_commits():
    holder = postgres.Connection(URL)
    holder.execute(sqlite.BEGIN_IMMEDIATE)
    pid = holder.raw.get_backend_pid()
    written, failed = threading.Event(), []

    def write():
        try:
            with postgres.Connection(URL) as writer:
                writer.execute(sqlite.BEGIN_IMMEDIATE)
                writer.execute("SELECT 1")
            written.set()
        except Exception as exc:
            failed.append(repr(exc))

    thread = threading.Thread(target=write, daemon=True)
    thread.start()
    try:
        assert written.wait(PATIENCE), (
            failed or f"the second writer still waited after {PATIENCE} s behind an idle holder"
        )
        assert alive(pid) == 0
    finally:
        holder.close()
        thread.join(PATIENCE)


def holds(first_lock, second_lock, patience=5.0):
    first = postgres.Connection(URL)
    got = threading.Event()

    def second():
        with postgres.Connection(URL) as writer:
            second_lock(writer)
            got.set()

    try:
        first_lock(first)
        thread = threading.Thread(target=second, daemon=True)
        thread.start()
        granted = got.wait(patience)
    finally:
        first.close()
    thread.join(PATIENCE)
    return granted


def behind(*holds: tuple[str, str, float]) -> list[dict[str, Any]]:
    """The holders a collected claim names after it waited behind these holds, each (ledger or whole, operation,
    seconds), which follow one another on connections of their own."""
    taken = [threading.Event() for _ in holds]

    def hold(at: int) -> None:
        kind, operation, seconds = holds[at]
        with lock_timing.named((operation,)), closing(postgres.Connection(URL)) as holder, holder:
            holder.execute(sqlite.BEGIN_IMMEDIATE) if kind == "whole" else holder.lock_ledger("one")
            taken[at].set()
            time.sleep(seconds)

    threads = [threading.Thread(target=hold, args=(at,), daemon=True) for at in range(len(holds))]
    threads[0].start()
    assert taken[0].wait(PATIENCE)
    for thread in threads[1:]:
        thread.start()
        time.sleep(0.2)
    with write_parts.collecting() as parts, request_metrics.command("POST", "/api/v1/ledgers/one/operations"):
        with lock_timing.named(("apply_task_update",)), closing(postgres.Connection(URL)) as writer, writer:
            with request_metrics.waiting():
                writer.lock_ledger("one")
    for thread in threads:
        thread.join(PATIENCE)
    return parts[0].get("holders", [])


def test_writers_of_two_ledgers_hold_their_locks_at_once():
    assert holds(lambda c: c.lock_ledger("one"), lambda c: c.lock_ledger("two"))


def test_a_second_writer_of_the_same_ledger_waits() -> None:
    assert not holds(lambda c: c.lock_ledger("one"), lambda c: c.lock_ledger("one"), patience=2.0)
    named = behind(("ledger", "apply_ops", 1.2), ("ledger", "expire_alerts", 1.2))
    assert [each.get("operation") for each in named] == ["apply_ops", "expire_alerts"]
    for each in named:
        assert each["where"] == "database"
        assert (each["process"], each["program"]) == (os.getpid(), postgres.application_name())


def test_a_whole_store_writer_and_a_ledger_writer_exclude_each_other() -> None:
    assert not holds(lambda c: c.execute(sqlite.BEGIN_IMMEDIATE), lambda c: c.lock_ledger("one"), patience=2.0)
    assert not holds(lambda c: c.lock_ledger("one"), lambda c: c.execute(sqlite.BEGIN_IMMEDIATE), patience=2.0)
    assert [each.get("operation") for each in behind(("whole", "transaction", 1.5))] == ["transaction"]


def test_a_cold_command_reads_credentials_while_the_writer_lock_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    slug = f"credentials-{uuid.uuid4().hex[:12]}"
    repository = postgres.PostgresLedgerRepository(URL)
    repository.migrate()
    repository.import_document(slug, STATE)
    token = repository.token(slug)
    cold = postgres.PostgresLedgerRepository(URL)
    monkeypatch.setattr(cold, "_ready", set())
    monkeypatch.setattr(ledger, "repository", cold)
    monkeypatch.setattr(postgres, "LOCK_TRIES", 1)
    with repository.connect() as holder, holder:
        holder.execute(sqlite.BEGIN_IMMEDIATE)
        holder.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
        assert ledger.local_credentials(slug, "", True) == {"X-Ledger-Token": token}
        assert ledger.local_credentials(f"{slug}-missing", "", True) == {"X-Ledger-Token": ""}


def test_an_uninitialized_database_has_no_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        postgres, "SESSION", {**postgres.SESSION, "options": f"{postgres.SESSION['options']} -c search_path=pg_temp"}
    )
    address = psycopg2.extensions.make_dsn(URL, application_name=f"empty-{uuid.uuid4().hex[:12]}")
    assert postgres.PostgresLedgerRepository(address).token("missing") is None
