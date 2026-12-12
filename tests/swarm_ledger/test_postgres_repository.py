import os
import subprocess
import uuid

import pytest

from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger import narrow_write_cases
from tests.swarm_ledger.test_hierarchy_reads import PLAN_A, STATE

URL = os.environ.get("LEDGER_TEST_POSTGRES_URL", "")
CONTENT = {
    "title": "Store",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "One", "description": "d"}],
    "tasks": [
        {
            "title": "first",
            "phase": "p1",
            "lane": "eng",
            "description": "Store the admitted agent claim in the same transaction as its task revision and outbox event, preserving the current task fields and allowing the relay to publish each committed revision once after the write succeeds. Done when the stored claim names the admitted agent and the outbox identifies that task.",
        }
    ],
}
CLAIM = {"op": "task_update", "id": "u1", "by": "eng", "item": "tasks/t1", "fields": {"state": "claimed"}}
READS = [
    ("children", None),
    ("children", "plans/a"),
    ("children", "phases/p1"),
    ("subtree", None),
    ("subtree", "plans/a"),
    ("subtree", "slices/s1"),
    ("ancestors", "tasks/t4"),
    ("ancestors", "tasks/t7"),
    ("dependents", "tasks/t1"),
    ("dependents", "tasks/t6"),
]

pytestmark = pytest.mark.skipif(not URL, reason="the Ledger writer lock workflow sets LEDGER_TEST_POSTGRES_URL")


def fresh(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def imported(tmp_path):
    slug = fresh("hierarchy")
    shared = postgres.PostgresLedgerRepository(URL)
    shared.migrate()
    local = sqlite.SQLiteLedgerRepository(tmp_path / sqlite.DATABASE)
    for repository in (shared, local):
        repository.import_document(slug, STATE)
    return shared, local, slug


def test_every_hierarchy_read_on_postgres_matches_the_sqlite_repository(imported):
    shared, local, slug = imported
    assert [(row["node"], row["depth"]) for row in shared.nodes(slug, "subtree", "plans/a")] == PLAN_A
    for read, node in READS:
        assert shared.nodes(slug, read, node) == local.nodes(slug, read, node), (read, node)
    assert shared.rebuild(slug) == local.rebuild(slug)


def test_an_imported_postgres_ledger_exports_reads_and_snapshots_as_stored(imported):
    shared, local, slug = imported
    assert shared.exists(slug)
    assert shared.export_document(slug) == local.export_document(slug)
    assert shared.read(slug, "tasks/t2") == local.read(slug, "tasks/t2")
    names, flags = ("phases", "followups"), ("done", "out_of_scope")
    expected = {"phases": [{}, {"done": True}, {}, {}], "followups": []}
    assert sqlite.read_flags(postgres.Database(URL), slug, names, flags) == expected
    assert sqlite.read_flags(local.path.parent, slug, names, flags) == expected
    assert shared.token(slug)
    assert slug in [summary["slug"] for summary in shared.list_summaries()]
    with shared.snapshot() as snapshot, local.snapshot() as stored:
        assert slug in snapshot.slugs()
        assert snapshot.document(slug) == shared.get_document(slug)
        assert snapshot.hierarchy(slug) == stored.hierarchy(slug)


def test_a_postgres_ledger_write_advances_its_revision_and_records_its_events():
    slug = fresh("writes")
    shared = postgres.PostgresLedgerRepository(URL)
    shared.migrate()
    assert shared.create(slug, CONTENT)
    created = shared.get_document(slug)["_meta"]["rev"]
    claimed, rejected = shared.apply_ops(slug, ops=[CLAIM])
    assert rejected == []
    assert claimed["_meta"]["rev"] > created
    assert shared.get_document(slug)["tasks"][0]["state"] == "claimed"
    assert [event for event in shared.export_document(slug)["_meta"]["events"] if event["rev"] > created]
    with pytest.raises(sqlite.Missing):
        shared.export_document(fresh("missing"))


def test_a_ledger_write_succeeds_after_the_database_restarts() -> None:
    slug = fresh("restart")
    shared = postgres.PostgresLedgerRepository(URL)
    shared.migrate()
    assert shared.create(slug, CONTENT)
    subprocess.run(["docker", "restart", "writer-lock-postgres"], check=True, capture_output=True)
    subprocess.run(
        [
            "docker",
            "exec",
            "writer-lock-postgres",
            "sh",
            "-c",
            "until pg_isready -h 127.0.0.1 -p 5432 -d ledger; do sleep 0.1; done",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    claimed, rejected = shared.apply_ops(slug, ops=[CLAIM])
    assert not rejected
    assert claimed["tasks"][0]["state"] == "claimed"


def test_the_postgres_relay_journal_holds_each_revision_once_and_drops_it():
    slug = fresh("journal")
    shared = postgres.PostgresLedgerRepository(URL)
    shared.migrate()
    for _ in range(2):
        shared.hold_revision("inbox", slug, 3)
    for revision in (5, 7):
        shared.hold_revision("inbox", slug, revision)
    assert shared.held_revisions()["inbox"][slug] == [3, 5, 7]
    shared.release_revisions("inbox", slug, 4, 5)
    assert shared.held_revisions()["inbox"][slug] == [3, 7]
    shared.drop_revisions("inbox", slug)
    assert slug not in shared.held_revisions().get("inbox", {})


def shared_store(name: str) -> postgres.PostgresLedgerRepository:
    repository = postgres.PostgresLedgerRepository(URL)
    repository.migrate()
    return repository


@pytest.mark.parametrize("scenario", sorted(narrow_write_cases.SCENARIOS))
def test_a_narrow_claim_on_postgres_stores_what_the_whole_write_stores(monkeypatch, scenario: str) -> None:
    narrow_write_cases.assert_same_write(shared_store, scenario, monkeypatch)


@pytest.mark.parametrize("prepare", narrow_write_cases.FALLBACKS)
def test_a_claim_the_narrow_write_cannot_prove_on_postgres_writes_nothing(monkeypatch, prepare) -> None:
    narrow_write_cases.assert_falls_back(shared_store, prepare, monkeypatch)
