import json
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any, NoReturn

import pytest
from redis.exceptions import ResponseError

from scripts.ci_lab import audit_command, compact, scheduler
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_audit_runtime import HEAD, SOURCE, Harness
from tests.ci_lab.test_audit_runtime import harness as harness
from tests.ci_lab.test_scheduler import HEAD_A, Run, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab

UNITS = (unit(1), unit(2), unit(3))
Queued = list[tuple[str, tuple[Any, ...]]]


@pytest.fixture
def grading(lab: Callable[..., Run]) -> Run:
    run = lab({HEAD_A: plan({"lint": UNITS[:2], "types": UNITS[2:]})})
    run.push(HEAD_A)
    run.tick(1000)
    return run


def _queued(run: Run, name: str, monkeypatch: pytest.MonkeyPatch) -> Queued:
    """Record every command a pipeline sends or queues on the grade key name."""
    sent: Queued = []
    client = run.lab.client
    pipeline = client.pipeline

    def piped(*args: Any, **options: Any) -> Any:
        pipe = pipeline(*args, **options)
        command = pipe.execute_command

        def recorded(*inner: Any, **more: Any) -> Any:
            if len(inner) > 1 and inner[1] == name:
                sent.append((str(inner[0]).upper(), inner[2:]))
            return command(*inner, **more)

        pipe.execute_command = recorded
        return pipe

    monkeypatch.setattr(client, "pipeline", piped)
    return sent


def _writes(sent: Queued) -> Queued:
    return [(command, args) for command, args in sent if command in {"SET", "HSET", "HDEL", "DEL"}]


def _fields(state: scheduler.State) -> dict[str, str]:
    """Return the hash fields a grade state is stored as: each top level key's JSON value, the unit refs in order
    under units and each slot's JSON under unit:<ref>."""
    document = asdict(state)
    fields = {key: json.dumps(value) for key, value in document.items() if key != "units"}
    fields["units"] = json.dumps(list(document["units"]))
    fields.update({f"unit:{name}": json.dumps(slot) for name, slot in document["units"].items()})
    return fields


def _store_fields(client: Any, state: scheduler.State) -> str:
    """Store a grade state as its hash fields in reverse order, so the hash returns its last unit field first."""
    name = scheduler.GRADES + state.run
    client.delete(name)
    client.hset(name, mapping=dict(reversed(_fields(state).items())))
    return name


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_saved_grade_reads_back_as_the_state_it_saved_with_its_units_in_order(grading: Run) -> None:
    state = grading.grade(HEAD_A)
    first = ref(UNITS[0])
    changed = replace(state, units={**state.units, first: replace(state.units[first], outcome="passed")})
    grading.engine.save(changed)
    read = grading.engine.grade(state.run)
    assert read == changed
    assert grading.lab.build(0, Policy()).grade(state.run) == changed
    assert read is not None
    assert list(read.units) == [ref(item) for item in UNITS]


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_missing_grade_reads_as_none(grading: Run) -> None:
    assert grading.engine.grade("grade-v1-missing") is None


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_grade_read_raises_any_error_but_the_wrong_type_of_a_string_grade(
    grading: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = grading.grade(HEAD_A).run

    def refused(name: str) -> NoReturn:
        raise ResponseError("NOPERM this user has no permissions to run the 'hgetall' command")

    monkeypatch.setattr(grading.lab.client, "hgetall", refused)
    with pytest.raises(ResponseError, match="^NOPERM"):
        grading.engine.grade(run)


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_save_after_one_unit_changes_queues_only_that_unit_s_field(
    grading: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = grading.grade(HEAD_A)
    grading.engine.save(state)
    second = ref(UNITS[1])
    changed = replace(state, units={**state.units, second: replace(state.units[second], outcome="failed")})
    sent = _queued(grading, scheduler.GRADES + state.run, monkeypatch)
    grading.engine.save(changed)
    assert _writes(sent) == [("HSET", (f"unit:{second}", json.dumps(asdict(changed.units[second]))))]
    assert grading.engine.grade(state.run) == changed


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_save_that_changes_nothing_queues_no_write_to_the_grade_key_and_still_takes_a_revision(
    grading: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = grading.grade(HEAD_A)
    grading.engine.save(state)
    before = grading.lab.client.hget(scheduler.REVISIONS, state.run)
    sent = _queued(grading, scheduler.GRADES + state.run, monkeypatch)
    grading.engine.save(state)
    assert before is not None
    assert _writes(sent) == []
    assert grading.lab.client.hget(scheduler.REVISIONS, state.run) == str(int(before) + 1)
    assert grading.lab.client.hgetall(scheduler.GRADES + state.run) == _fields(state)


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_grade_stored_as_fields_in_another_order_reads_its_units_in_the_stored_unit_order(grading: Run) -> None:
    state = grading.grade(HEAD_A)
    name = _store_fields(grading.lab.client, state)
    assert list(grading.lab.client.hgetall(name))[0] == f"unit:{ref(UNITS[-1])}"
    read = grading.engine.grade(state.run)
    assert read == state
    assert read is not None
    assert list(read.units) == [ref(item) for item in UNITS]


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_grade_stored_as_one_json_string_reads_back_and_its_next_save_stores_its_fields(
    grading: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = grading.grade(HEAD_A)
    name = scheduler.GRADES + state.run
    client = grading.lab.client
    client.delete(name)
    client.set(name, json.dumps(asdict(state)))
    assert grading.engine.grade(state.run) == state
    sent = _queued(grading, name, monkeypatch)
    grading.engine.save(replace(state, hold=7))
    assert client.type(name) == "hash"
    assert client.hgetall(name) == _fields(replace(state, hold=7))
    assert (client.hget(name, "hold"), client.hget(name, "units")) == ("7", json.dumps([ref(item) for item in UNITS]))
    assert [command for command, _ in _writes(sent)] == ["DEL", "HSET"]


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_save_removes_a_stored_field_its_grade_no_longer_holds(grading: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    state = grading.grade(HEAD_A)
    name = _store_fields(grading.lab.client, state)
    grading.lab.client.hset(name, "unit:static:gone", "{}")
    sent = _queued(grading, name, monkeypatch)
    grading.engine.save(state)
    assert _writes(sent) == [("HDEL", ("unit:static:gone",))]
    assert grading.lab.client.hgetall(name) == _fields(state)


@pytest.mark.feature("lab-grade-hash-fields")
def test_a_live_grade_with_no_recorded_origin_takes_it_from_its_stored_fields(grading: Run) -> None:
    state = grading.grade(HEAD_A)
    client = grading.lab.client
    recorded = client.hgetall(scheduler.ORIGINS)
    _store_fields(client, state)
    client.delete(scheduler.ORIGINS)
    origins = grading.engine._origins()
    assert origins == {state.run: {"tier": state.tier, "repo": state.repo, "head": state.head, "ref": state.ref}}
    assert client.hgetall(scheduler.ORIGINS) == recorded


@pytest.mark.feature("lab-grade-hash-fields")
def test_compaction_reads_a_grade_stored_as_fields_and_leaves_it_unwritten(grading: Run) -> None:
    state = grading.grade(HEAD_A)
    name = _store_fields(grading.lab.client, state)
    stored = grading.lab.client.hgetall(name)
    assert compact.compact(grading.lab.client, grading.lab.objects) == Counter()
    assert grading.lab.client.hgetall(name) == stored


@pytest.mark.feature("lab-grade-hash-fields")
def test_the_audit_command_reads_a_source_grade_stored_as_fields(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import redis

    _store_fields(harness.client, harness.source)
    monkeypatch.setattr(redis.Redis, "from_url", lambda *args, **kwargs: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    options = audit_command.Options(HEAD, SOURCE, "wrong", "crew", "http://lab:8800", 10.0)
    with pytest.raises(ValueError, match="^audit source repository or head differs$"):
        audit_command.build(options, {"CI_LAB_REDIS_URL": "redis://lab/0"})
