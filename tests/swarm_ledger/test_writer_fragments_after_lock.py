import json
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.repository import sqlite, tracked, writer_copy
from tests.swarm_ledger.test_copy_before_lock import Held
from tests.swarm_ledger.test_repository_outbox import CONTENT

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("ledger-writer-hold")]
STORE = cast(Any, sqlite.SQLiteLedgerRepository)
TASKS = 18000
JOIN = {"op": "join", "id": "join", "by": "eng"}
ADD = {
    "op": "task_add",
    "id": "add",
    "by": "swarm",
    "task": "new",
    "title": "new task",
    "description": CONTENT["tasks"][0]["description"],
    "phase": "p1",
    "lane": "eng",
}


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("fragment-holds") / sqlite.DATABASE
    tasks = [{**CONTENT["tasks"][0], "title": f"task {index}"} for index in range(TASKS)]
    repo = STORE(path)
    assert repo.create("ledger", {**CONTENT, "tasks": tasks}, "swarm")
    state = repo.get_document("ledger")
    member = {"role": "member", "joined_at": 1, "last_seen": 1, "claims": [], "handled_rev": 1}
    state["_meta"]["members"] = {f"agent-{index}": dict(member) for index in range(13000)}
    state["_meta"]["join_history"] = {f"agent-{index}": [index + 1] for index in range(24000)}
    state["_meta"]["stamps"] = {f"tasks/old-{index}": {"rev": 1, "at": 1, "by": "swarm"} for index in range(65000)}
    repo.import_document("ledger", state, replace=True)
    repo.apply_ops("ledger", ops=[JOIN], copy_state=False)
    return path


@pytest.fixture
def repo(large: Path) -> Iterator[Any]:
    yield STORE(large)


def phase_times(patch: pytest.MonkeyPatch, target: Any, repo: Any, result: dict[str, float]) -> None:
    lock = type(repo.domain.LOCK.ledger("ledger"))
    acquire, release, step = lock.acquire, lock.release, request_metrics.step
    started_cpu = 0.0

    def acquired(value: Any) -> bool:
        nonlocal started_cpu
        granted = acquire(value)
        started_cpu = time.thread_time()
        return bool(granted)

    def released(value: Any) -> None:
        result["held_cpu_s"] = time.thread_time() - started_cpu
        release(value)

    patch.setattr(lock, "acquire", acquired)
    patch.setattr(lock, "release", released)

    @contextmanager
    def timed(name: str) -> Iterator[None]:
        wall, cpu = time.perf_counter(), time.thread_time()
        try:
            with step(name):
                yield
        finally:
            if target.holder == threading.get_ident():
                result[f"{name}_wall_s"] = result.get(f"{name}_wall_s", 0.0) + time.perf_counter() - wall
                result[f"{name}_cpu_s"] = result.get(f"{name}_cpu_s", 0.0) + time.thread_time() - cpu

    patch.setattr(request_metrics, "step", timed)


def measured(patch: pytest.MonkeyPatch, target: Any, repo: Any, delay: float = 0.0) -> dict[str, float]:
    result = {"document_s": 0.0, "detach_s": 0.0, "bound_s": 0.0, "binding_held_s": 0.0}
    phase_times(patch, target, repo, result)
    for name in ("document", "detached", "bound"):
        module = tracked if name == "bound" else writer_copy
        original = getattr(module, name)

        def wrap(function: Callable[..., Any], label: str) -> Callable[..., Any]:
            depth = threading.local()

            def timed(*args: Any, **kwargs: Any) -> Any:
                nested = getattr(depth, "active", False)
                if nested:
                    return function(*args, **kwargs)
                depth.active = True
                started = time.perf_counter()
                try:
                    if label == "bound" and delay:
                        time.sleep(delay)
                    return function(*args, **kwargs)
                finally:
                    elapsed = time.perf_counter() - started
                    field = {"document": "document_s", "detached": "detach_s", "bound": "bound_s"}[label]
                    result[field] += elapsed
                    if label == "bound" and target.holder == threading.get_ident():
                        result["binding_held_s"] += elapsed
                    depth.active = False

            return timed

        patch.setattr(module, name, wrap(original, name))
    return result


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize("operation", [ADD, {**JOIN, "id": "join-again", "by": "new-join"}], ids=["add", "join"])
def test_current_size_writer_holds_under_half_a_second(
    repo: Any, monkeypatch: pytest.MonkeyPatch, operation: dict[str, Any]
) -> None:
    repo._prepare("ledger")
    held = Held(monkeypatch, repo)
    parts = measured(monkeypatch, held, repo)
    state, rejected = repo.apply_ops("ledger", ops=[operation], copy_state=False)
    result = {"tasks": TASKS, "held_s": held.seconds, **parts}
    assert not rejected
    assert STORE(repo.path).get_document("ledger") == state
    assert held.seconds <= 0.5, json.dumps(result, sort_keys=True)
    assert parts["binding_held_s"] == 0.0, result
    pytest.fail("[DEBUG-ledger-hold] " + json.dumps(result, sort_keys=True))


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_slow_fragment_preparation_cannot_hold_the_ledger_lock(repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    repo._prepare("ledger")
    held = Held(monkeypatch, repo)
    parts = measured(monkeypatch, held, repo, delay=0.55)
    state, rejected = repo.apply_ops("ledger", ops=[{**JOIN, "id": "slow", "by": "another"}], copy_state=False)
    assert not rejected
    assert STORE(repo.path).get_document("ledger") == state
    assert held.seconds <= 0.5, {"held_s": held.seconds, **parts}


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_returned_generations_stay_immutable_and_match_immediate_reads(tmp_path: Path) -> None:
    repo = STORE(tmp_path / sqlite.DATABASE)
    assert repo.create("ledger", CONTENT, "swarm")
    first, rejected = repo.apply_ops("ledger", ops=[JOIN], copy_state=False)
    assert not rejected
    saved = json.loads(json.dumps(first))
    second, rejected = repo.apply_ops("ledger", ops=[ADD], copy_state=False)
    assert not rejected
    assert first == saved
    assert STORE(repo.path).get_document("ledger") == second
    assert second["_meta"]["rev"] > first["_meta"]["rev"]


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_a_three_quarter_second_hold_is_reported_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import lock_timing
    from tests.swarm_ledger.test_ledger_lock_timing import Clock, Raw, connection

    clock = Clock()
    records: list[dict[str, Any]] = []
    monkeypatch.setattr(lock_timing, "sample", clock.read)
    monkeypatch.setattr(lock_timing, "emit", records.append)
    found = connection(Raw(clock))
    found.lock_ledger("ledger")
    clock.advance(0.05, 0.1)
    found.commit()
    found.commit()
    assert len(records) == 1
    assert records[0]["wall_ms"] == pytest.approx(750)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_a_later_commit_is_visible_while_an_earlier_writer_prepares_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = STORE(tmp_path / sqlite.DATABASE)
    assert repo.create("ledger", CONTENT, "swarm")
    repo._prepare("ledger")
    entered, resume = threading.Event(), threading.Event()
    owner = 0
    binding = tracked.bound

    def paused(fragment: Any) -> object:
        if threading.get_ident() == owner and not entered.is_set():
            entered.set()
            assert resume.wait(30)
        return binding(fragment)

    def first_write() -> Any:
        nonlocal owner
        owner = threading.get_ident()
        return repo.apply_ops("ledger", ops=[{"op": "add", "id": "first", "thread": "chat", "text": "first"}])

    monkeypatch.setattr(tracked, "bound", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_write)
        try:
            assert entered.wait(10)
            observed = STORE(repo.path).get_document("ledger")
            assert [row["id"] for row in observed["chat"]] == ["first"]
            later = pool.submit(
                repo.apply_ops, "ledger", ops=[{"op": "add", "id": "later", "thread": "chat", "text": "later"}]
            )
            newest, rejected = later.result(timeout=10)
            assert not rejected
            assert [row["id"] for row in newest["chat"]] == ["first", "later"]
        finally:
            resume.set()
        older, rejected = first.result(timeout=10)
    assert not rejected
    assert older["_meta"]["rev"] < newest["_meta"]["rev"]
    assert repo.get_document("ledger") == newest
    assert repo.current("ledger").writer == newest


def write_elsewhere(path: Path) -> None:
    STORE(path).apply_ops("ledger", ops=[{"op": "add", "id": "external", "thread": "chat", "text": "external"}])


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_transaction_writers_remain_complete_after_an_external_refresh(tmp_path: Path) -> None:
    repo = STORE(tmp_path / sqlite.DATABASE)
    assert repo.create("ledger", CONTENT, "swarm")
    with repo.transaction() as transaction:
        previous = transaction.entry("ledger")
        state = previous.mutable()
        state["tasks"][0]["title"] = "stored via transaction"
        state["_meta"]["rev"] += 1
        transaction.write("ledger", previous, state, [])
    child = get_context("spawn").Process(target=write_elsewhere, args=(repo.path,))
    child.start()
    child.join(10)
    if child.is_alive():
        child.terminate()
        child.join(10)
        pytest.fail("the independent writer did not finish")
    assert child.exitcode == 0
    stored, rejected = repo.apply_ops("ledger", ops=[JOIN])
    assert not rejected
    assert stored["tasks"][0]["title"] == "stored via transaction"
    assert repo.current("ledger").writer == stored
    assert not repo.current("ledger").bindings
    assert STORE(repo.path).get_document("ledger") == stored
