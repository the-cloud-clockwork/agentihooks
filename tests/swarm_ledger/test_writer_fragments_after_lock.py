import gc
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from types import FrameType
from typing import Any, cast

import pytest

from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.repository import mutation, sqlite, tracked, writer_copy
from tests.swarm_ledger.test_copy_before_lock import Held
from tests.swarm_ledger.test_repository_outbox import CONTENT

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("ledger-writer-hold")]
STORE = cast(Any, sqlite.SQLiteLedgerRepository)
SIZES = {"tasks": 18000, "members": 13000, "join_history": 24000, "stamps": 65000}
SMALL = {"tasks": 30, "members": 3, "join_history": 4, "stamps": 5}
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


def stored(path: Path, sizes: dict[str, int]) -> Any:
    repo = STORE(path)
    assert repo.create("ledger", CONTENT, "swarm")
    state = repo.get_document("ledger")
    meta, first = state.pop("_meta"), state["tasks"][0]
    state["tasks"] = [{**first, "id": f"t{index + 1}", "title": f"task {index}"} for index in range(sizes["tasks"])]
    member = {"role": "member", "joined_at": 1, "last_seen": 1, "claims": [], "handled_rev": 1}
    meta["members"] = {f"agent-{index}": dict(member) for index in range(sizes["members"])}
    meta["join_history"] = {f"agent-{index}": [index + 1] for index in range(sizes["join_history"])}
    meta["stamps"] = {f"tasks/old-{index}": {"rev": 1, "at": 1, "by": "swarm"} for index in range(sizes["stamps"])}
    assert repo.create_document("ledger", state, meta, replace=True)
    return repo


def seeded(path: Path, sizes: dict[str, int]) -> Any:
    repo = stored(path, sizes)
    repo.apply_ops("ledger", ops=[JOIN], copy_state=False)
    return repo


@contextmanager
def without_process_costs() -> Iterator[None]:
    tracer, collecting = sys.gettrace(), gc.isenabled()
    sys.settrace(None)
    gc.disable()
    try:
        yield
    finally:
        if collecting:
            gc.enable()
        sys.settrace(tracer)


@pytest.fixture(scope="module")
def large(tmp_path_factory: pytest.TempPathFactory) -> Any:
    with without_process_costs():
        return stored(tmp_path_factory.mktemp("fragment-holds") / sqlite.DATABASE, SIZES)


@pytest.fixture(scope="module")
def repo(large: Any) -> Any:
    with without_process_costs():
        large.apply_ops("ledger", ops=[JOIN], copy_state=False)
    return large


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


def burn() -> None:
    ends = time.thread_time() + 0.55
    while time.thread_time() < ends:
        pass


def rehearsed(repo: Any, operation: dict[str, Any]) -> None:
    """The gate reuses a pass by the functions its tracer saw, so each operation measured untraced also runs traced."""
    with TemporaryDirectory(dir=repo.path.parent) as folder:
        small = seeded(Path(folder) / sqlite.DATABASE, SMALL)
        _, rejected = small.apply_ops("ledger", ops=[operation], copy_state=False)
    assert not rejected


def write_within_half_a_second(repo: Any, patch: pytest.MonkeyPatch, operation: dict[str, Any]) -> None:
    rehearsed(repo, operation)
    with without_process_costs():
        repo._prepare("ledger")
        held = Held(patch, repo)
        parts = measured(patch, held, repo)
        state, rejected = repo.apply_ops("ledger", ops=[operation], copy_state=False)
        result = json.dumps({"tasks": len(state["tasks"]), "held_s": held.seconds, **parts}, sort_keys=True)
        print(result)
        assert not rejected
        assert parts["held_cpu_s"] <= 0.5, result
        assert parts["binding_held_s"] == 0.0, result
        assert STORE(repo.path).get_document("ledger") == state


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_the_large_ledger_is_stored_at_its_full_size(large: Any) -> None:
    with large.connect() as connection:
        found = connection.execute("SELECT count(*) FROM work_nodes WHERE node_id LIKE 'tasks/%'").fetchone()
    assert found == (SIZES["tasks"],)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize("operation", [ADD, {**JOIN, "id": "join-again", "by": "new-join"}], ids=["add", "join"])
def test_current_size_writer_holds_under_half_a_second(
    repo: Any, monkeypatch: pytest.MonkeyPatch, operation: dict[str, Any]
) -> None:
    write_within_half_a_second(repo, monkeypatch, operation)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_a_writer_slowed_inside_its_lock_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, apply = seeded(tmp_path / sqlite.DATABASE, SMALL), mutation.apply

    def slow(*args: Any, **kwargs: Any) -> Any:
        burn()
        return apply(*args, **kwargs)

    monkeypatch.setattr(mutation, "apply", slow)
    with pytest.raises(AssertionError, match='"held_cpu_s": (0\\.[5-9]|[1-9])'):
        write_within_half_a_second(repo, monkeypatch, ADD)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize("cost", ["tracer", "collection"])
def test_what_the_test_process_adds_is_not_the_writers_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cost: str
) -> None:
    repo, apply = seeded(tmp_path / sqlite.DATABASE, SMALL), mutation.apply
    tracer, thresholds, armed, burned = sys.gettrace(), gc.get_threshold(), False, 0

    def traced(frame: FrameType, event: str, _: object) -> None:
        nonlocal burned
        if event == "call" and frame.f_code is apply.__code__:
            burned += 1
            burn()

    def collected(phase: str, _: dict[str, int]) -> None:
        nonlocal armed, burned
        if armed and phase == "start":
            armed = False
            burned += 1
            burn()

    def applied(*args: Any, **kwargs: Any) -> Any:
        nonlocal armed
        armed = True
        try:
            return apply(*args, **kwargs)
        finally:
            armed = False

    rehearsed(repo, ADD)
    if cost == "collection":
        monkeypatch.setattr(mutation, "apply", applied)
        gc.callbacks.append(collected)
        gc.set_threshold(1)
    else:
        sys.settrace(traced)
    try:
        write_within_half_a_second(repo, monkeypatch, ADD)
    finally:
        if cost == "collection":
            gc.set_threshold(*thresholds)
            gc.callbacks.remove(collected)
        else:
            sys.settrace(tracer)
    assert burned


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_the_current_size_ledger_is_written_once_and_loaded_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []
    insert, load = STORE._insert, sqlite.load

    def inserted(repo: Any, connection: Any, slug: str, state: dict[str, Any], *args: Any) -> None:
        if len(state["tasks"]) == SMALL["tasks"]:
            steps.append("write")
        insert(repo, connection, slug, state, *args)

    def loaded(*args: Any) -> Any:
        if steps:
            steps.append("load")
        return load(*args)

    monkeypatch.setattr(STORE, "_insert", inserted)
    monkeypatch.setattr(sqlite, "load", loaded)
    repo = seeded(tmp_path / sqlite.DATABASE, SMALL)
    repo._prepare("ledger")
    assert steps == ["write", "load"]
    state = repo.get_document("ledger")
    found = {"tasks": len({task["id"] for task in state["tasks"]})}
    found |= {name: len(state["_meta"][name]) for name in ("members", "join_history", "stamps")}
    assert found == {**SMALL, "members": SMALL["members"] + 1, "join_history": SMALL["join_history"] + 1}


@pytest.mark.feature("ledger-writer-fragments-after-lock")
def test_slow_fragment_preparation_cannot_hold_the_ledger_lock(repo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    operation = {**JOIN, "id": "slow", "by": "another"}
    rehearsed(repo, operation)
    with without_process_costs():
        repo._prepare("ledger")
        held = Held(monkeypatch, repo)
        parts = measured(monkeypatch, held, repo, delay=0.55)
        state, rejected = repo.apply_ops("ledger", ops=[operation], copy_state=False)
        assert not rejected
        assert STORE(repo.path).get_document("ledger") == state
    result = json.dumps({"held_s": held.seconds, **parts}, sort_keys=True)
    print(result)
    assert parts["bound_s"] >= 0.55, result
    assert parts["binding_held_s"] == 0.0, result
    assert parts["held_cpu_s"] <= 0.5, result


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
