"""A ledger write copies no whole ledger while it holds the ledger lock: neither the first write of a process nor one
that publishes a plan."""

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm_ledger.repository import entry as entry_module
from scripts.swarm_ledger.repository import sqlite, tracked
from tests.swarm_ledger import test_writer_stamps
from tests.swarm_ledger.test_repository_outbox import CHAT, CLAIM, CONTENT, store

pytestmark = pytest.mark.unit
TASKS = 15000
FEW = 200
STORE = cast(Any, sqlite.SQLiteLedgerRepository)
STAMPS = cast(Any, test_writer_stamps)
PLAN = {"op": "plan_add", "id": "plan", "by": "planner", "plan": "new", "title": "New plan"}
RENAMED = {"op": "phase_update", "id": "named", "by": "planner", "item": "phases/p1", "fields": {"title": "Renamed"}}
MISSING = {"op": "phase_update", "id": "gone", "by": "planner", "item": "phases/gone", "fields": {"title": "Gone"}}
SECOND = {**CHAT, "id": "m2", "text": "again"}


class Held:
    """The containers copied and the seconds passed while a write held the ledger lock."""

    def __init__(self, patch: pytest.MonkeyPatch, repo: Any) -> None:
        self.copied, self.seconds, self.holder, self.since = 0, 0.0, 0, 0.0
        lock = cast(Any, type(repo.domain.LOCK.ledger("ledger")))
        acquire, release = lock.acquire, lock.release

        def acquired(ledger: Any) -> bool:
            acquire(ledger)
            self.holder, self.since = threading.get_ident(), time.perf_counter()
            return True

        def released(ledger: Any) -> None:
            self.holder, self.seconds = 0, time.perf_counter() - self.since
            release(ledger)

        patch.setattr(lock, "acquire", acquired)
        patch.setattr(lock, "release", released)
        patch.setattr(tracked, "made", self.counting(tracked.made))
        for kind in (tracked.TrackedDict, tracked.TrackedList):
            patch.setattr(kind, "__deepcopy__", self.counting(getattr(kind, "__deepcopy__")))

    def counting(self, copying: Any) -> Any:
        def counted(value: object, *args: Any) -> object:
            if self.holder == threading.get_ident() and isinstance(value, (dict, list)):
                self.copied += 1
            return copying(value, *args)

        return counted

    def __repr__(self) -> str:
        return f"{self.copied} containers copied under the ledger lock, held {self.seconds:.2f} s"


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("large") / sqlite.DATABASE
    task = {**CONTENT["tasks"][0]}
    tasks = [{**task, "title": f"task {index}"} for index in range(TASKS)]
    assert STORE(path).create("ledger", {**CONTENT, "tasks": tasks}, "swarm")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Any]:
    warm = cast(Any, store(tmp_path))
    warm.apply_ops("ledger", ops=[CLAIM])
    yield warm


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_the_first_write_of_a_process_copies_no_whole_ledger_under_the_lock(
    large: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cold = STORE(large)
    loaded: list[int] = []
    load = sqlite.load  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    held = Held(monkeypatch, cold)
    monkeypatch.setattr(sqlite, "load", lambda *args: loaded.append(held.holder) or load(*args))
    _, rejected = cold.apply_ops("ledger", ops=[{**CHAT, "id": "first"}], copy_state=False)
    assert rejected == []
    assert held.copied < FEW, held
    assert loaded == [0]


@pytest.mark.feature("ledger-write-copies-before-lock")
@pytest.mark.parametrize("refused", [False, True])
def test_a_write_that_publishes_a_plan_copies_no_whole_ledger_under_the_lock(
    large: Path, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    warm = STORE(large)
    warm.apply_ops("ledger", ops=[{**CHAT, "id": f"warm-{refused}"}], copy_state=False)
    held = Held(monkeypatch, warm)
    ops = [{**PLAN, "plan": f"plan-{refused}"}, RENAMED, *([MISSING] if refused else [])]
    state, rejected = warm.apply_ops("ledger", ops=ops, copy_state=False)
    assert rejected == (["plan", "named", "gone"] if refused else [])
    assert len(state["tasks"]) == TASKS
    assert held.copied < FEW, held


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_a_refused_plan_batch_is_undone_whole_and_keeps_the_checkbox_change_sent_with_it(repo: Any) -> None:
    before = repo.get_document("ledger")
    kept = STAMPS.cached(repo).writer["tasks"][1]
    change = {"path": "tasks/t1/out_of_scope", "value": True}
    state, rejected = repo.apply_ops("ledger", changes=[change], ops=[PLAN, RENAMED, MISSING])
    assert rejected == ["plan", "named", "gone"]
    assert [state[key] for key in ("title", "overview", "plans", "phases")] == [
        before[key] for key in ("title", "overview", "plans", "phases")
    ]
    assert state["tasks"][0]["out_of_scope"] is True
    assert [comment["text"] for comment in state["tasks"][0]["comments"]] == ["Out of scope."]
    assert state["tasks"][1] == before["tasks"][1]
    assert STAMPS.cached(repo).writer["tasks"][1] is kept
    assert "tasks/t1/out_of_scope" in state["_meta"]["stamps"]
    assert STORE(repo.path).get_document("ledger") == state == STAMPS.cached(repo).writer


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_a_write_of_another_process_between_the_copy_and_the_lock_is_kept(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cold = STORE(repo.path)
    lock = cast(Any, type(repo.domain.LOCK.ledger("ledger")))
    acquire = lock.acquire
    pending = [CHAT]

    def overtaken(ledger: Any) -> bool:
        if pending:
            repo.apply_ops("ledger", ops=[pending.pop()])
        return acquire(ledger)

    monkeypatch.setattr(lock, "acquire", overtaken)
    cold.apply_ops("ledger", ops=[SECOND])
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]] == ["hello", "again"]
    assert stored == cold.get_document("ledger") == STAMPS.cached(cold).writer


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_first_writes_at_once_make_one_copy_and_all_land(repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    cold = STORE(repo.path)
    whole: list[object] = []
    real, started = entry_module.writing, threading.Barrier(4)

    def slow(*args: Any) -> dict[str, Any]:
        whole.append(args)
        time.sleep(0.05)
        return real(*args)

    def write(index: int) -> None:
        started.wait(10)
        cold.apply_ops("ledger", ops=[{**CHAT, "id": f"m{index}"}])

    monkeypatch.setattr(entry_module, "writing", slow)
    threads = [threading.Thread(target=write, args=(index,)) for index in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(whole) == 1
    stored = STORE(repo.path).get_document("ledger")
    assert sorted(message["id"] for message in stored["chat"]) == ["m0", "m1", "m2", "m3"]


@pytest.mark.feature("ledger-write-copies-before-lock")
@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
def test_a_write_that_fails_once_it_is_stored_gives_the_copy_back(
    repo: Any, monkeypatch: pytest.MonkeyPatch, failure: type[BaseException]
) -> None:
    entry = STAMPS.cached(repo)

    def broken(slug: str, names: object) -> None:
        raise failure("drop failed")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite.artifact_files, "drop", broken)
        with pytest.raises(failure, match="drop failed"):
            repo.apply_ops("ledger", ops=[CHAT])
    assert entry.writer == entry.state
    assert not entry.out
    repo.apply_ops("ledger", ops=[SECOND])
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]] == ["hello", "again"]
    assert stored == repo.get_document("ledger")


@pytest.mark.feature("ledger-write-copies-before-lock")
def test_a_reader_that_loads_a_write_first_leaves_the_copy_of_that_write(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sqlite.artifact_files.drop

    def reading(slug: str, names: Any) -> None:
        assert repo.current("ledger").writer is None
        real(slug, names)

    monkeypatch.setattr(sqlite.artifact_files, "drop", reading)
    repo.apply_ops("ledger", ops=[CHAT])
    entry = STAMPS.cached(repo)
    assert entry.writer == entry.state
    assert [message["text"] for message in entry.state["chat"]] == ["hello"]


@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
@pytest.mark.parametrize("behind", [1, 3])
def test_a_copy_older_than_the_last_writes_is_renewed_before_the_lock(
    repo: Any, monkeypatch: pytest.MonkeyPatch, behind: int
) -> None:
    monkeypatch.setattr(sqlite, "CHANGES_KEPT", 2)
    other = STORE(repo.path)
    for index in range(behind):
        other.apply_ops("ledger", ops=[{**CHAT, "id": f"other-{index}", "text": f"other {index}"}])
    held = Held(monkeypatch, repo)
    renewed: list[int] = []
    document = sqlite.document
    monkeypatch.setattr(sqlite, "document", lambda *args: renewed.append(held.holder) or document(*args))
    repo.apply_ops("ledger", ops=[SECOND])
    assert renewed == [0]
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]] == [*(f"other {index}" for index in range(behind)), "again"]
    assert stored == repo.get_document("ledger") == STAMPS.cached(repo).writer


@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
def test_an_old_copy_a_reader_loaded_is_made_whole_before_the_lock(repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = STORE(repo.path)
    assert reader.current("ledger").writer is None
    repo.apply_ops("ledger", ops=[CHAT])
    held = Held(monkeypatch, reader)
    whole: list[int] = []
    real = entry_module.writing
    monkeypatch.setattr(entry_module, "writing", lambda *args: whole.append(held.holder) or real(*args))
    reader.apply_ops("ledger", ops=[SECOND])
    assert whole == [0]
    assert [message["text"] for message in reader.current("ledger").state["chat"]] == ["hello", "again"]


@pytest.mark.feature("ledger-write-refreshes-copy-before-lock")
def test_a_write_beside_one_that_has_the_copy_out_makes_no_whole_copy(
    repo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole: list[object] = []
    real, drop = entry_module.writing, sqlite.artifact_files.drop

    def committed(slug: str, names: Any) -> None:
        repo._prepare("ledger")
        drop(slug, names)

    monkeypatch.setattr(entry_module, "writing", lambda *args: whole.append(args) or real(*args))
    monkeypatch.setattr(sqlite.artifact_files, "drop", committed)
    repo.apply_ops("ledger", ops=[CHAT])
    repo.apply_ops("ledger", ops=[SECOND])
    assert whole == []
    assert STAMPS.cached(repo).writer == STORE(repo.path).get_document("ledger")
