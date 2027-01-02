"""The instruction expiry tick step ends the swarm's culture lines and seat notes through the coordination port and
the host's runtime enforcements and conditions through the host port once their time to live ran out."""

import json
from dataclasses import dataclass, replace
from importlib import import_module
from threading import Event
from typing import Any, cast

import pytest

from scripts import ttl
from scripts.swarm import cli, timing
from scripts.tick import engine, registry
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import FakeCoordination, FakeHost, fake_tools
from scripts.tick.adapters.host import JobHost
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain
from scripts.tick.steps import CallStep, host
from tests.swarm.test_cli import env as env

NOW = ttl.SHIPPED_AT_MS + 30 * ttl.DAY_MS
EFFECTS = frozenset({"coordination", "host"})


@dataclass
class _ExpiryView:
    box: dict[str, Any]

    def read(self, domain: Domain, key: str) -> object | None:
        return {"slug": "sw", "box": self.box}.get(key)


def _step() -> Any:
    import_module("scripts.tick.steps.instruction_expiry")
    return {step.name: step for step in registry.steps()}["instruction expiry"]


def _run(answers: dict[str, object], host: object, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Any]:
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    tools = fake_tools()
    cast(FakeCoordination, tools.coordination).answers.update(answers)
    cast(FakeHost, tools.host).answers["run"] = host
    values = {"tools": tools.for_effects(EFFECTS), "deadline": Deadline.after(5), "slug": "sw", "box": {}}
    lines = _step().call(import_module("scripts.swarm.tick"), values.__getitem__)
    return lines, tools


@pytest.mark.feature("instruction-expiry")
def test_instruction_expiry() -> None:
    """The instruction expiry step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        "instruction-expiry",
        EFFECTS,
    )


@pytest.mark.feature("instruction-expiry")
def test_ended_culture_notes_and_runtime_entries_are_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {"store:culture.expire": ["- old line"], "store:memory.expire": {"eng-1@sw": 2, "master@sw": 1}}
    host = {"enforcements": ["b43047b8"], "conditions": []}
    lines, tools = _run(answers, host, monkeypatch)
    assert lines == [
        "ended 1 culture lines by age",
        "retired 3 seat notes by age or cap",
        "ended 1 runtime enforcements: b43047b8",
    ]
    writes = [call.args for call in tools.coordination.calls if call.operation == "store_write"]
    assert writes == [("culture.expire", ("sw", NOW), {}), ("memory.expire", ("sw", NOW), {})]
    assert [call.args for call in tools.host.calls] == [({"job": "instruction expiry", "now_ms": NOW},)]


@pytest.mark.feature("instruction-expiry")
def test_nothing_ended_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lines, _ = _run({}, {"enforcements": [], "conditions": []}, monkeypatch)
    assert lines == []


@pytest.mark.feature("instruction-expiry")
def test_the_host_job_deletes_ended_runtime_enforcements_and_no_condition() -> None:
    from hooks.context import conditions, enforcement

    store = enforcement._store_path()
    store.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"id": "gone", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW - 8 * ttl.DAY_MS)},
        {"id": "live", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW)},
    ]
    store.write_text(json.dumps({"enforcements": rows}))
    directory = conditions.runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pre-Bash-kept.sh").write_text("exit 0\n")
    (directory / ".ttl.json").write_text(json.dumps({"pre-Bash-kept.sh": NOW - 1}))
    assert ttl.expire_local(NOW) == {"enforcements": ["gone"]}
    assert (directory / "pre-Bash-kept.sh").is_file()
    assert [row["id"] for row in json.loads(store.read_text())["enforcements"]] == ["live"]


@pytest.mark.feature("instruction-expiry")
def test_note_expiry_reads_the_learned_index_without_a_keyspace_scan_and_writes_only_due_seats(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.seats import SeatMemory

    store, _, _ = env
    memory = SeatMemory(store.redis)
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "2")
    live = {"occupant": "a", "text": "live", "at": NOW, "ends_at": NOW + ttl.DAY_MS, "maturity": "note"}
    ended = {**live, "text": "ended", "ends_at": NOW}
    seats = {"eng-1@sw": [live, ended], "eng-2@sw": [live, live], "eng-3@sw": [live, live, live], "eng-4@sw": [ended]}
    for seat, rows in seats.items():
        store.redis.rpush(memory.key(seat, "learned"), *(json.dumps(row) for row in rows))
    store.redis.sadd(memory.learned_index("sw"), "eng-1@sw", "eng-2@sw", "eng-3@sw")

    def scan(*args: object, **kwargs: object) -> Any:
        raise AssertionError("the tick scanned the keyspace")

    written: list[str] = []
    write = SeatMemory._write_learned

    def recorded(self: SeatMemory, address: str, *args: Any, **kwargs: Any) -> int:
        written.append(address)
        return write(self, address, *args, **kwargs)

    monkeypatch.setattr(store.redis, "scan_iter", scan)
    monkeypatch.setattr(SeatMemory, "_write_learned", recorded)
    assert memory.expire("sw", NOW) == {"eng-1@sw": 1, "eng-3@sw": 1}
    assert written == ["eng-1@sw", "eng-3@sw"]
    assert memory.learned("eng-1@sw")[1]["retired"]["by"] == "ttl"
    assert memory.learned("eng-3@sw")[0]["retired"]["by"] == "cap"
    assert all("retired" not in note for seat in ("eng-2@sw", "eng-4@sw") for note in memory.learned(seat))


@pytest.mark.feature("instruction-expiry")
def test_an_abandoned_expiry_deadline_leaves_the_pass_successful_and_the_rest_for_the_next_run(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks.context import enforcement
    from scripts.inbox.seats import SeatMemory

    store, _, _ = env
    memory = SeatMemory(store.redis)
    note = {"occupant": "a", "text": "ended", "at": NOW - 8 * ttl.DAY_MS, "ends_at": NOW - 1, "maturity": "note"}
    store.redis.rpush(memory.key("eng-1@sw", "learned"), json.dumps(note))
    store.redis.sadd(memory.learned_index("sw"), "eng-1@sw")
    store.redis.set(store.culture.key("sw"), "- expired instruction\n# retained")
    path = enforcement._store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"id": name, "message": name, "cadence": 3, "created_at": ttl.iso(at)}
        for name, at in (("gone", NOW - 8 * ttl.DAY_MS), ("live", NOW))
    ]
    path.write_text(json.dumps({"enforcements": rows}))
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    monkeypatch.setattr(enforcement, "_now_ms", lambda: NOW)
    clock = [0.0]
    waiting, release, finished = Event(), Event(), Event()
    write = StoreCoordination.store_write

    def slow(self: StoreCoordination, operation: str, *args: Any, **kwargs: Any) -> Any:
        found = write(self, operation, *args, **kwargs)
        if operation == "memory.expire" and not release.is_set():
            waiting.set()
            assert release.wait(30)
            clock[0] = 1.0
        return found

    monkeypatch.setattr(StoreCoordination, "store_write", slow)
    tools = replace(
        fake_tools(),
        coordination=StoreCoordination(store, "sw", "worker"),
        host=JobHost({}, {"instruction expiry": lambda request: ttl.expire_local(int(str(request["now_ms"])))}),
    )
    step = _step()
    call = step.call
    lines: list[str] = []

    def observed(tick: Any, get: Any) -> list[str]:
        try:
            found = call(tick, get)
            lines.extend(found)
            return cast(list[str], found)
        finally:
            finished.set()

    monkeypatch.setattr(step, "call", observed)
    monkeypatch.setattr(CallStep, "budget_s", property(lambda self: 0.1))
    box: dict[str, Any] = {}
    view = _ExpiryView(box)
    with timing.pass_record(store, "sw"):
        try:
            record = engine.run_step(step, Context(view, Deadline(5.0, lambda: clock[0]), tools))
            assert record.abandoned
            assert waiting.wait(30)
        finally:
            release.set()
            assert finished.wait(30)
        try:
            host.raise_held(box)
        except Exception as exc:
            host.held_failure(exc, box)
        outcome = cast(dict[str, Any], timing.PASS.get())["outcome"]
    assert outcome == "success"
    assert box == {}
    assert lines == ["left instruction expiry unfinished: its deadline expired; the next pass resumes it"]
    assert lines[0] in capsys.readouterr().err
    assert store.culture.get("sw") == "# retained"
    assert memory.learned("eng-1@sw")[0]["retired"]["by"] == "ttl"
    assert [row["id"] for row in json.loads(path.read_text())["enforcements"]] == ["gone", "live"]
    assert [row["id"] for row in enforcement._live(rows, NOW)] == ["live"]
    values = {"tools": tools.for_effects(EFFECTS), "deadline": Deadline.after(5), "slug": "sw", "box": box}
    assert call(import_module("scripts.swarm.tick"), values.__getitem__) == ["ended 1 runtime enforcements: gone"]
    assert call(import_module("scripts.swarm.tick"), values.__getitem__) == []
    assert box == {}
    assert len(memory.learned("eng-1@sw")) == 1
    assert [row["id"] for row in json.loads(path.read_text())["enforcements"]] == ["live"]


@pytest.mark.feature("instruction-expiry")
@pytest.mark.parametrize("error", [TimeoutError("store timed out"), ValueError("broken expiry")])
def test_an_expiry_error_with_time_left_still_fails_the_pass(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def fail(self: FakeHost, request: object, *, deadline: Deadline) -> object:
        raise error

    monkeypatch.setattr(FakeHost, "run", fail)
    tools = fake_tools().for_effects(EFFECTS)
    box: dict[str, Any] = {}
    values = {"tools": tools, "deadline": Deadline.after(5), "slug": "sw", "box": box}
    _step().call(import_module("scripts.swarm.tick"), values.__getitem__)
    with pytest.raises(type(error), match=str(error)):
        host.raise_held(box)
