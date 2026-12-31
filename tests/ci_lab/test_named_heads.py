import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import named_heads
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING

REPO = "https://github.com/acme/widgets"
HEAD, BASE = "a" * 40, "b" * 40
GATE = GradeRequest(REPO, HEAD, BASE, Priority.PULL_REQUEST, "app", False, gate=True, asked_ms=5, named_base=BASE)
WHOLE: dict[str, Any] = {"class": "promotion", "lane": "dev", "conclusion": "failure", "superseded": True}


def _engine(*grades: dict[str, Any]) -> Mock:
    return Mock(grades_of=Mock(return_value=[*grades]), client=Mock(hget=Mock(return_value=None)))


@pytest.mark.feature("lab-gate-head-whole-grade-first")
@pytest.mark.parametrize(
    "grades",
    [
        [],
        [{**WHOLE, "class": "pull_request", "lane": f"gate/{HEAD}"}],
        [{**WHOLE, "conclusion": None}],
        [{**WHOLE, "error": "cannot expand"}],
    ],
    ids=["none", "its-gate-grade", "superseded-before-its-end", "failed-expansion"],
)
def test_a_gate_head_without_a_whole_grade_is_held_for_one(grades: list[dict[str, Any]]) -> None:
    engine = _engine(*grades)
    assert named_heads.hold(engine, GATE, 9) == [f"received {HEAD} on dev, named by a gate run"]
    [call] = engine.client.hset.call_args_list
    hash_name, name, raw = call.args
    held = json.loads(raw)
    assert (hash_name, name) == (WAITING, named_heads.field(REPO))
    assert (held["lane"], held["ref"], held["since"]) == ("dev", "", 9)
    asked = held["request"]
    assert (asked["head"], asked["base"], asked["tier"], asked["gate"]) == (HEAD, BASE, Priority.PROMOTION, False)
    engine.client.hdel.assert_not_called()


@pytest.mark.feature("lab-gate-head-whole-grade-first")
@pytest.mark.parametrize(("head", "left"), [(HEAD, 1), ("c" * 40, 0)], ids=["same-head", "newer-head"])
def test_only_the_waiting_push_of_the_named_head_leaves(head: str, left: int) -> None:
    engine = _engine()
    engine.client.hget.return_value = json.dumps({"request": {"head": head}})
    named_heads.hold(engine, GATE, 9)
    assert engine.client.hdel.call_count == left


@pytest.mark.feature("lab-gate-head-whole-grade-first")
@pytest.mark.parametrize(
    ("changes", "grades"),
    [
        ({"gate": False}, []),
        ({"base": ""}, []),
        ({}, [WHOLE]),
        ({}, [{**WHOLE, "conclusion": None, "superseded": False}]),
    ],
    ids=["no-gate-request", "base-unread", "whole-grade-ended", "whole-grade-runs"],
)
def test_no_other_head_is_held(changes: dict[str, Any], grades: list[dict[str, Any]]) -> None:
    engine = _engine(*grades)
    request = GradeRequest(**{**vars(GATE), **changes})
    assert named_heads.hold(engine, request, 9) == []
    engine.client.hset.assert_not_called()


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_only_the_other_heads_of_the_same_repository_wait_behind_a_named_one() -> None:
    push, named = f"{REPO}|dev|3", named_heads.field(REPO)
    assert named_heads.waits_behind([push, named], push, REPO)
    assert not named_heads.waits_behind([push, named], named, REPO)
    assert not named_heads.waits_behind([push], push, REPO)
    assert not named_heads.waits_behind([push, named], "other|dev|3", "other")
