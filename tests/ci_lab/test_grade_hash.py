import json
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.grade_hash import NAMES, NOTE, closed_fields, grade_fields
from scripts.ci_lab.objects import unit_path
from scripts.ci_lab.units import Priority, Unit
from tests.ci_lab.test_audit_runtime import HEAD, Harness
from tests.ci_lab.test_audit_runtime import harness as harness
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, TREE, Run, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab

DIGEST = "d" * 64
REFUSAL = "^audit source inputs differ from the complete suite$"


def _test(number: int) -> Unit:
    return replace(unit(number, "test"), members=(f"tests/a.py::t{number}", "tests/a.py::u"), manifest_digest=DIGEST)


def _raw(run: Run, head: str) -> dict[str, str]:
    return run.lab.client.hgetall(scheduler.GRADES + run.grade(head).run)


@pytest.mark.feature("lab-closed-grade-names")
def test_a_closing_grade_leaves_out_the_names_of_its_test_units_and_says_where_they_are(
    lab: Callable[..., Run],
) -> None:
    tests, static, stats = (_test(1), _test(2)), unit(3), unit(4, "stats")
    gates = {"unit": tests, "lint": (static,), "stats": (stats,)}
    run = lab({HEAD_A: plan(gates)})
    for item in (*tests, stats):
        run.cache(item)
    run.push(HEAD_A)
    run.tick(1000)
    live = _raw(run, HEAD_A)
    assert NOTE not in live
    assert [json.loads(live[f"unit:{ref(item)}"])["members"] for item in tests] == [
        list(item.members) for item in tests
    ]
    before = scheduler.summary(run.grade(HEAD_A))
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 1.0})
    run.tick(1100)
    closed = run.grade(HEAD_A)
    assert closed.conclusion == "success"
    raw = _raw(run, HEAD_A)
    assert json.loads(raw[NOTE]) == {"test_units_without_names": 2, "names": NAMES}
    assert {name: slot.members for name, slot in closed.units.items()} == {
        ref(tests[0]): [],
        ref(tests[1]): [],
        ref(static): list(static.members),
        ref(stats): list(stats.members),
    }
    assert [closed.units[ref(item)].manifest_digest for item in tests] == [DIGEST, DIGEST]
    shown = scheduler.summary(closed)
    assert (shown["units"], shown["run"]) == ({"total": 4, "final": 4}, before["run"])
    run.engine.save(closed)
    assert _raw(run, HEAD_A) == raw


@pytest.mark.feature("lab-closed-grade-names")
def test_a_newer_head_supersedes_a_closed_grade_without_names(lab: Callable[..., Run]) -> None:
    first, second = _test(1), _test(2)
    run = lab({HEAD_A: plan({"unit": (first,)}), HEAD_B: plan({"unit": (first, second)})})
    run.cache(first)
    run.push(HEAD_A)
    run.tick(1000)
    assert run.grade(HEAD_A).units[ref(first)].members == []
    run.push(HEAD_B)
    run.tick(2000)
    assert run.grade(HEAD_A).superseded
    assert json.loads(_raw(run, HEAD_A)[NOTE])["test_units_without_names"] == 1
    newer = run.grade(HEAD_B).units
    assert [newer[ref(item)].members for item in (first, second)] == [list(first.members), list(second.members)]
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, second)]


@pytest.mark.feature("lab-closed-grade-names")
def test_a_push_grade_reuses_a_closed_merge_group_grade_without_names(lab: Callable[..., Run]) -> None:
    suite, lint = _test(1), unit(3)
    run = lab(
        {
            HEAD_A: scheduler.frame(Priority.QUEUE, TREE, BASE, {"unit": (suite,)}),
            HEAD_B: scheduler.frame(Priority.PROMOTION, TREE, BASE, {"unit": (suite,), "lint": (lint,)}),
        }
    )
    run.cache(suite)
    run.push(HEAD_A, lane="gh-readonly-queue/dev/pr-1", event="merge_group", action="checks_requested")
    run.tick(1000)
    assert run.grade(HEAD_A).units[ref(suite)].members == []
    run.push(HEAD_B, lane="dev")
    run.tick(1100)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, lint)]
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 1.0})
    run.tick(1200)
    pushed = run.grade(HEAD_B)
    assert (pushed.conclusion, pushed.units[ref(suite)].manifest_digest) == ("success", DIGEST)
    assert json.loads(_raw(run, HEAD_B)[NOTE])["test_units_without_names"] == 1


@pytest.mark.feature("lab-closed-grade-names")
def test_the_note_names_the_place_the_manifests_are_kept() -> None:
    key = _test(1).key
    digits = key.rpartition("-")[2]
    assert NAMES.replace("<the 64 hex digits that end the unit's key>", digits) == unit_path("test", key, "manifest")


@pytest.mark.feature("lab-closed-grade-names")
def test_a_test_unit_without_a_manifest_digest_keeps_its_names(harness: Harness) -> None:
    slot = next(iter(harness.source.units.values()))
    slot.manifest_digest = ""
    fields = closed_fields(asdict(harness.source))
    assert scheduler.parse_grade(fields).units[f"test:{slot.key}"].members == slot.members != []
    assert json.loads(fields[NOTE])["test_units_without_names"] == 1
    for held in harness.source.units.values():
        held.manifest_digest = ""
    document = asdict(harness.source)
    assert closed_fields(document) == grade_fields(document)
    for held in document["units"].values():
        del held["manifest_digest"]
    assert closed_fields(document) == grade_fields(document)


def _closed(harness: Harness) -> None:
    harness.source = scheduler.parse_grade(closed_fields(asdict(harness.source)))
    assert all(slot.members == [] for slot in harness.source.units.values())


@pytest.mark.feature("lab-closed-grade-names")
def test_the_audit_accepts_a_grade_with_names_and_one_without(harness: Harness) -> None:
    named = harness.lab().suite(HEAD)
    _closed(harness)
    assert harness.lab().suite(HEAD) == named
    slot = next(iter(harness.source.units.values()))
    slot.members = list(harness.units[0].members)
    assert harness.lab().suite(HEAD) == named


@pytest.mark.feature("lab-closed-grade-names")
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"manifest_digest": ""}, REFUSAL),
        ({"manifest_digest": "other"}, REFUSAL),
        ({"members": ["other"]}, REFUSAL),
        ({"key": ""}, "^audit source does not hold the complete suite$"),
    ],
)
def test_the_audit_refuses_a_nameless_test_unit_its_key_and_digest_do_not_vouch_for(
    harness: Harness, change: dict[str, Any], message: str
) -> None:
    _closed(harness)
    for name, value in change.items():
        setattr(next(iter(harness.source.units.values())), name, value)
    with pytest.raises(ValueError, match=message):
        harness.lab().suite(HEAD)


@pytest.mark.feature("lab-closed-grade-names")
def test_the_audit_refuses_when_neither_side_has_a_digest(harness: Harness) -> None:
    _closed(harness)
    for slot in harness.source.units.values():
        slot.manifest_digest = ""
    harness.units = tuple(replace(item, manifest_digest="") for item in harness.units)
    with pytest.raises(ValueError, match=REFUSAL):
        harness.lab().suite(HEAD)
