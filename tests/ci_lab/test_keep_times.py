import json
import re
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any, NoReturn

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.grade_hash import grade_fields
from scripts.storage.errors import StoreGone
from tests.ci_lab.test_grade_rewrite import records as records
from tests.ci_lab.test_scheduler import HEAD_A, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab

MEASURED = re.compile(r"\d+\.\d+(?= s)|\d+(?= calls)")


@pytest.fixture
def grading(lab: Callable[..., Run]) -> Run:
    run = lab({HEAD_A: plan({"lint": (unit(1), unit(2))})})
    run.push(HEAD_A)
    run.tick(1000)
    return run


def printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [row for row in capsys.readouterr().out.splitlines() if row.startswith("keep of ")]


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [MEASURED.sub("N", row) for row in printed(capsys)]


def size(fields: dict[str, str]) -> int:
    return sum(map(len, fields.values()))


def calls(capsys: pytest.CaptureFixture[str]) -> tuple[int, int]:
    [line] = printed(capsys)
    read, write = re.findall(r"\((\d+) calls", line)
    return int(read), int(write)


@pytest.mark.feature("lab-keep-line")
def test_a_kept_grade_names_its_parts_its_sizes_and_what_changed(
    grading: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    state = grading.grade(HEAD_A)
    held = grade_fields(asdict(state))
    after = replace(state, hold=77)
    capsys.readouterr()
    grading.engine._keep(after)
    assert lines(capsys) == [
        f"keep of {state.run!r} took N s, N s on the processor: document N s, read N s (N calls, N s waited), "
        f"fields N s, write N s (N calls, N s waited); 2 units, held {len(held)} fields of {size(held)} bytes, "
        "changed 1 of 2 bytes, removed 0, tries 1"
    ]
    assert grading.grade(HEAD_A) == after


@pytest.mark.feature("lab-keep-line")
def test_a_keep_that_met_another_writer_counts_its_tries(
    grading: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state, client = grading.grade(HEAD_A), grading.lab.client
    pipeline, raced = client.pipeline, list[str]()

    def racing(*args: Any, **options: Any) -> Any:
        pipe = pipeline(*args, **options)
        multi = pipe.multi

        def writing() -> None:
            if not raced:
                raced.append(state.run)
                client.hset(scheduler.GRADES + state.run, "hold", json.dumps(1))
            multi()

        pipe.multi = writing
        return pipe

    monkeypatch.setattr(client, "pipeline", racing)
    capsys.readouterr()
    grading.engine._keep(replace(state, hold=77))
    [line] = lines(capsys)
    assert line.endswith("changed 1 of 2 bytes, removed 0, tries 2")


@pytest.mark.feature("lab-keep-line")
def test_a_keep_the_store_refuses_prints_its_line_and_still_raises(
    grading: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state, client = grading.grade(HEAD_A), grading.lab.client
    pipeline = client.pipeline

    def refused() -> NoReturn:
        raise StoreGone("Connection reset by peer")

    def failing(*args: Any, **options: Any) -> Any:
        pipe = pipeline(*args, **options)
        pipe.execute = refused
        return pipe

    monkeypatch.setattr(client, "pipeline", failing)
    capsys.readouterr()
    with pytest.raises(StoreGone):
        grading.engine._keep(replace(state, hold=77))
    [line] = lines(capsys)
    assert line.endswith("tries 1, ended on StoreGone")


@pytest.mark.feature("lab-keep-line")
def test_a_refused_read_is_named_as_a_read(
    grading: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(*_: Any) -> NoReturn:
        raise StoreGone("Connection reset by peer")

    state = grading.grade(HEAD_A)
    monkeypatch.setattr(scheduler, "stored_grade", refused)
    capsys.readouterr()
    with pytest.raises(StoreGone):
        grading.engine._keep(state)
    [line] = lines(capsys)
    assert line.endswith(
        "document N s, read N s (N calls, N s waited); 2 units, nothing staged, tries 0, ended on StoreGone"
    )


@pytest.mark.feature("lab-keep-line")
def test_a_save_outside_the_keep_step_prints_no_line(grading: Run, capsys: pytest.CaptureFixture[str]) -> None:
    state = grading.grade(HEAD_A)
    capsys.readouterr()
    grading.engine.save(replace(state, hold=77))
    assert lines(capsys) == []


@pytest.mark.feature("lab-keep-line")
def test_a_keep_on_records_counts_the_calls_of_its_read_and_of_its_write(
    records: list[Any], grading: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state, other = grading.grade(HEAD_A), records[1]
    grading.engine.client = records[0]
    grading.engine.save(state)
    capsys.readouterr()
    grading.engine._keep(replace(state, hold=77))
    alone = calls(capsys)
    assert all(alone)
    stage, raced = scheduler.stage_fields, list[str]()

    def racing(*args: Any) -> None:
        stage(*args)
        if not raced:
            raced.append(state.run)
            other.hset(scheduler.GRADES + state.run, "hold", json.dumps(1))

    monkeypatch.setattr(scheduler, "stage_fields", racing)
    grading.engine._keep(replace(state, hold=78))
    met = calls(capsys)
    assert raced
    assert met[1] > alone[1]
