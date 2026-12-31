import json
import subprocess
import threading
import tracemalloc
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm_ledger import ledger_closed, ledger_core, ledger_server
from scripts.swarm_ledger.api import resources, routes, summary, task_list
from tests.swarm_ledger.test_task_list_memory import SLUG, TASKS, Handler, document, services

pytestmark = pytest.mark.unit

TABS = 4
CHAT = 2000
OBJECTS = ("meta", "phase_status")
FIRST = {"tasks": 20, "phases": 40, "followups": 50, "alerts": 50, "slices": 100, "freezes": 100, "plans": 50}
NEWEST = {"notifications": 50}


def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    doc = document(TASKS)
    doc["chat"] = doc["chat"][:CHAT]
    doc["_meta"].update(stamps={}, members={}, events=[])
    repository = SQLiteLedgerRepository(tmp_path / "ledger.sqlite3")
    repository.adopts = False
    repository.import_document(SLUG, cast(dict[str, Any], ledger_core.normalize(doc)))
    monkeypatch.setattr(ledger_server, "repository", repository)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", {})
    monkeypatch.setattr(task_list, "HELD", {})
    monkeypatch.setattr(ledger_server, "doctor_holds", lambda slug: ("", False))
    monkeypatch.setattr(ledger_server.core, "now_ms", lambda: 1)
    server: Any = services(repository)
    server.ledger.section = ledger_server.ledger_section
    return server


def refused(*args: object, **kwargs: object) -> Any:
    raise AssertionError("task rows were loaded")


def get(server: Any, path: str) -> dict[str, Any]:
    handler = Handler(f"/api/v1/ledgers/{SLUG}/{path}")
    routes.handle(handler, server)
    status, body = cast(tuple[int, str], handler.sent)
    assert status == 200, f"{path} answered {status}: {body[:200]}"
    return json.loads(body)


def section(server: Any, name: str) -> None:
    if name in OBJECTS:
        get(server, f"sections/{name}")
        return
    offset: int | None = 0
    while offset is not None:
        offset = get(server, f"sections/{name}?offset={offset}&limit=100")["next_offset"]


def first(server: Any, name: str, limit: int) -> None:
    reply = get(server, f"{name}?state=open&offset=0&limit={limit}")
    if name in NEWEST and reply.get("total", 0) > limit:
        get(server, f"{name}?state=open&offset={reply['total'] - limit}&limit={limit}")


def seed(server: Any) -> None:
    for name in (*OBJECTS, *(part for part in summary.LIST_PARTS if part not in FIRST)):
        section(server, name)
    for name, limit in {**FIRST, **NEWEST}.items():
        first(server, name, limit)


def replay(server: Any, event: dict[str, Any]) -> None:
    touched = set(event.get("patch", {}).get("o", {})) | set(event.get("rows", {}))
    for key in touched:
        name = "meta" if key == "_meta" else key
        if name in FIRST or name in NEWEST:
            first(server, name, {**FIRST, **NEWEST}[name])
        else:
            section(server, name)
    assert get(server, "sections/meta")["data"]["_meta"]["rev"] == event["rev"]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_repository_reads_one_ledger_generation_without_loading_its_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_ledger.repository import sqlite
    from scripts.swarm_ledger.repository.postgres import PostgresLedgerRepository

    repository = served(tmp_path, monkeypatch).repository
    before = repository.task_rows(SLUG)[0]
    repository.apply_ops(SLUG, ops=[{"op": "join", "id": "generation-join", "by": "engineer"}])
    after = repository.task_rows(SLUG)[0]
    assert after > before
    monkeypatch.setattr(repository, "task_rows", refused)
    monkeypatch.setattr(sqlite, "fetched", refused)
    assert repository.generation(SLUG) == after
    with pytest.raises(sqlite.Missing) as missing:
        repository.generation("absent")
    assert missing.value.args == ("absent",)
    assert getattr(PostgresLedgerRepository, "generation", None) is getattr(
        sqlite.SQLiteLedgerRepository, "generation", 0
    )


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_scalar_sections_and_a_warm_meta_answer_without_loading_task_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = served(tmp_path, monkeypatch).repository
    generation = repository.generation(SLUG)
    warm = ledger_server.ledger_section(SLUG, "meta")
    monkeypatch.setattr(repository, "task_rows", refused)
    assert ledger_server.ledger_section(SLUG, "meta") == warm
    assert all(isinstance(ledger_server.ledger_section(SLUG, name), list) for name in summary.LIST_PARTS)
    assert len(ledger_server.ledger_section(SLUG, "chat")) == CHAT
    assert repository.generation(SLUG) == generation


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("name", ["meta", "marks", "phase_status"])
def test_a_task_based_section_rebuilds_after_a_write_moves_the_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    repository = served(tmp_path, monkeypatch).repository
    ledger_server.ledger_section(SLUG, name)
    builds: list[str] = []
    part, marks_part = summary.part, summary.marks_part
    monkeypatch.setattr(summary, "part", lambda *args: builds.append(args[0]) or part(*args))
    monkeypatch.setattr(summary, "marks_part", lambda *args: builds.append("marks") or marks_part(*args))
    ledger_server.ledger_section(SLUG, name)
    assert builds == []
    repository.apply_ops(SLUG, ops=[{"op": "join", "id": "rebuild-join", "by": "engineer"}])
    ledger_server.ledger_section(SLUG, name)
    assert builds == [name]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_open_task_first_pages_at_one_generation_order_the_tasks_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = served(tmp_path, monkeypatch)
    first(server, "tasks", FIRST["tasks"])
    orders: list[int] = []
    page_order = summary.page_order

    def counted(rows: list[tuple[int, dict[str, Any]]]) -> list[tuple[int, dict[str, Any]]]:
        orders.append(len(rows))
        return page_order(rows)

    monkeypatch.setattr(summary, "page_order", counted)
    for _ in range(3):
        first(server, "tasks", FIRST["tasks"])
    assert orders == []
    server.repository.apply_ops(
        SLUG, ops=[{"op": "task_rank", "id": "order-rank", "item": "tasks/t7", "rank": "urgent"}]
    )
    reply = get(server, f"tasks?state=open&offset=0&limit={FIRST['tasks']}")
    assert len(orders) == 1
    assert reply["data"][0]["id"] == "t7"


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_task_order_holds_one_order_per_stored_rows_up_to_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "ORDERS", {})
    stores = [[{"id": f"t{n}", "title": "Held", "state": "open"}] for n in range(summary.ORDERS_KEPT)]
    built: list[int] = []
    ordered = summary.ordered_view

    def counted(name: str, rows: list[Any]) -> list[tuple[int, dict[str, Any]]]:
        built.append(id(rows))
        return ordered(name, rows)

    monkeypatch.setattr(summary, "ordered_view", counted)
    for _ in range(2):
        for rows in stores:
            assert summary.view_rows("tasks", rows)[0][1]["id"] == rows[0]["id"]
    assert built == [id(rows) for rows in stores]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_task_order_drops_closed_tasks_beyond_the_kept_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(summary, "ORDERS", {})
    ended = ledger_closed.KEPT + 2
    rows = [{"id": f"c-{n}", "state": "done"} for n in range(ended)] + [{"id": "open-1", "state": "open"}]
    kept = summary.view_rows("tasks", rows)
    assert [row["id"] for _, row in kept] == [f"c-{n}" for n in range(2, ended)] + ["open-1"]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_a_task_order_rebuilt_for_a_reused_rows_id_is_evicted_last(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[Any] = [{"id": "open-1", "state": "open"}]
    stale: list[Any] = []
    held: dict[int, tuple[list[Any], list[tuple[int, dict[str, Any]]]]] = {id(rows): (stale, [])}
    held.update({-n: ([], []) for n in range(1, summary.ORDERS_KEPT)})
    monkeypatch.setattr(summary, "ORDERS", held)
    summary.view_rows("tasks", rows)
    summary.view_rows("tasks", [{"id": "open-2", "state": "open"}])
    assert summary.ORDERS[id(rows)][0] is rows
    assert -1 not in summary.ORDERS


SEED_JS = Path(ledger_server.__file__).with_name("static") / "js" / "seed.js"
SEED_STUBS = """
const renders = [];
const reply = (data) => Promise.resolve({ ok: true, json: () => Promise.resolve(data) });
const OPEN_ROWS = { tasks: [{ id: "t2", state: "open" }], freezes: [{ id: "f1", task: "t2", state: "open" }] };
const readSection = (name) => reply({ data: name === "meta" ? { title: "Seeded", sections: {}, _meta: { rev: 6 } } : [] });
const readOpen = (name) => reply({ data: OPEN_ROWS[name] || [], total: (OPEN_ROWS[name] || []).length });
const readThread = readOpen;
const resourceRead = (name, read, apply, redraw) => read().then(apply).finally(redraw);
const afterTables = () => Promise.resolve();
const clearReads = () => {}, retryReads = () => {}, readFailed = () => false, readPending = () => false;
const closedRow = () => false, resume = () => {}, doc = {}, meta = {};
const receiveLedger = (state) => renders.push(state);
"""
SEED_AFTER_SNAPSHOT = """
receiveSnapshot({ title: "Shown", tasks: [{ id: "t2", state: "open" }], freezes: [], _meta: { rev: 5 } });
renders.length = 0;
seed().then(() => console.log(JSON.stringify(renders)));
"""


def seed_renders_after_snapshot() -> list[dict[str, Any]]:
    lines = SEED_JS.read_text(encoding="utf-8").splitlines()
    source = "\n".join(line.removeprefix("export ") for line in lines if not line.startswith("import "))
    script = f"{SEED_STUBS}{source}\n{SEED_AFTER_SNAPSHOT}"
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return cast(list[dict[str, Any]], json.loads(done.stdout))


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_a_reseed_after_a_snapshot_renders_once_with_the_read_freeze() -> None:
    [state] = seed_renders_after_snapshot()
    assert state["_meta"] == {"rev": 6, "partial": False}
    assert state["title"] == "Seeded"
    assert state["freezes"] == [{"id": "f1", "task": "t2", "state": "open"}]
    assert state["tasks"] == [{"id": "t2", "state": "open"}]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_a_generation_read_adopts_only_the_legacy_ledger_it_names(tmp_path: Path) -> None:
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    for name in ("alpha", "beta"):
        legacy = {"title": name, "tasks": [{"id": "t1", "title": name}], "_meta": {"rev": 1}}
        (tmp_path / f"{name}.json").write_text(json.dumps(legacy))
    repository = SQLiteLedgerRepository(tmp_path / "ledgers.sqlite3")
    generation = repository.generation("alpha")
    assert (tmp_path / "beta.json").exists() and not (tmp_path / "alpha.json").exists()
    assert generation == repository.task_rows("alpha")[0]


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("count", [25, 100])
def test_a_section_page_serializes_only_a_linear_number_of_bytes(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    rows = [
        {"id": index, "text": 'é漢🙂\\"\n' * 80, "nested": [True, None, {"value": index}]} for index in range(count)
    ]
    dumps = json.dumps
    serialized = 0
    calls = 0

    def measured(value: object, **kwargs: Any) -> str:
        nonlocal serialized, calls
        result = dumps(value, **kwargs)
        serialized += len(result.encode())
        calls += 1
        return result

    with monkeypatch.context() as context:
        context.setattr(resources.json, "dumps", measured)
        page = resources.section_page(rows, {"limit": count})
    size = resources.reply_size(page)
    assert page == resources.closed_reply(rows, count, 0)
    assert size <= resources.MAX_REPLY
    assert serialized <= 4 * size, f"{count} rows: {calls} dumps serialized {serialized} bytes for a {size} byte page"


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("offset", [0, 9, 10])
@pytest.mark.parametrize("tail", [False, True])
def test_a_unicode_section_page_preserves_the_exact_limit_and_cursor(
    monkeypatch: pytest.MonkeyPatch, offset: int, tail: bool
) -> None:
    rows = [{"text": 'é漢🙂\\"\n' * 20, "id": index} for index in range(offset + 2 + (not tail))]
    expected = resources.closed_reply(rows[offset : offset + 2], len(rows), offset)
    size = resources.reply_size(expected)
    monkeypatch.setattr(resources, "MAX_REPLY", size)
    assert resources.section_page(rows, {"offset": offset, "limit": 2}) == expected
    monkeypatch.setattr(resources, "MAX_REPLY", size - 1)
    page = resources.section_page(rows, {"offset": offset, "limit": 2})
    assert page == resources.closed_reply(rows[offset : offset + 1], len(rows), offset)
    assert resources.reply_size(page) <= size - 1


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_page_seeds_and_change_rereads_at_one_revision_peak_under_half_a_task_dump(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = served(tmp_path, monkeypatch)
    seed(server)
    generation = server.repository.generation(SLUG)
    revision = get(server, "sections/meta")["data"]["_meta"]["rev"]
    event = {"rev": revision, "patch": {"o": {"_meta": {}, "chat": {}}}, "rows": {"tasks": {}}}
    rows = task_list.rows(server.repository, SLUG)[2]
    dump = len(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    barrier = threading.Barrier(TABS)
    failures: list[BaseException] = []

    def tab() -> None:
        try:
            barrier.wait()
            seed(server)
            replay(server, event)
        except Exception as exc:
            failures.append(exc)

    threads = [threading.Thread(target=tab) for _ in range(TABS)]
    tracemalloc.start()
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not failures, failures[0]
    assert server.repository.generation(SLUG) == generation
    assert peak < dump // 2, f"{TABS} page tabs seeding and replaying peaked at {peak} bytes; task rows dump is {dump}"
