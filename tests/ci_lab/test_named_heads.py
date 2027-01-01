import json
from dataclasses import replace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts.ci_lab import named_heads
from scripts.ci_lab.beside import LOGGER_NAME
from scripts.ci_lab.grade_state import Slot
from scripts.ci_lab.inbox import Head
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.reconciliation import FRESH_MS
from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab.test_scheduler import fake_redis

REPO = "https://github.com/acme/widgets"
HEAD, BASE, BEFORE = "a" * 40, "b" * 40, "c" * 40
PUSH = GradeRequest(REPO, HEAD, BEFORE, Priority.PROMOTION, "app", False)
GATE = GradeRequest(REPO, HEAD, BASE, Priority.PULL_REQUEST, "app", False, gate=True, asked_ms=5, named_base=BASE)
LANE = f"gate/{HEAD}"
WHOLE: dict[str, Any] = {
    "run": "whole",
    "class": "promotion",
    "lane": "dev",
    "conclusion": "failure",
    "superseded": True,
}


def _units(kind: str = "mutant", outcome: str = "passed") -> Mock:
    return Mock(repo=REPO, units={"one": Slot(kind, "key", [], outcome=outcome)})


def _engine(*grades: dict[str, Any], push: GradeRequest | None = PUSH, state: Mock | None = None) -> Mock:
    raw = None if push is None else json.dumps(vars(push))
    return Mock(
        grades_of=Mock(return_value=[*grades]),
        grade=Mock(return_value=state or _units()),
        client=Mock(get=Mock(return_value=raw)),
    )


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
    assert named_heads.hold(engine, GATE, LANE, 9) == [f"received {HEAD} on dev, named by a gate run"]
    [call] = engine.client.hset.call_args_list
    hash_name, name, raw = call.args
    held = json.loads(raw)
    assert (hash_name, name) == (WAITING, named_heads.field(REPO))
    assert (held["lane"], held["ref"], held["since"]) == ("dev", "", 9)
    asked = held["request"]
    assert (asked["head"], asked["base"], asked["tier"], asked["gate"]) == (HEAD, BEFORE, Priority.PROMOTION, False)


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_a_push_to_dev_is_remembered_and_a_push_to_another_lane_is_not() -> None:
    engine = _engine()
    assert named_heads.hold(engine, PUSH, "dev", 9) == []
    assert named_heads.hold(engine, PUSH, "main", 9) == []
    [call] = engine.client.set.call_args_list
    assert json.loads(call.args[1])["base"] == BEFORE
    assert call.kwargs == {"px": FRESH_MS}
    engine.client.hset.assert_not_called()


@pytest.mark.feature("lab-gate-head-whole-grade-first")
@pytest.mark.parametrize(
    ("gate", "push", "grades"),
    [
        (False, PUSH, []),
        (True, None, []),
        (True, PUSH, [WHOLE]),
        (True, PUSH, [{**WHOLE, "conclusion": None, "superseded": False}]),
    ],
    ids=["no-gate-request", "no-push-seen", "whole-grade-ended", "whole-grade-runs"],
)
def test_no_other_head_is_held(gate: bool, push: GradeRequest | None, grades: list[dict[str, Any]]) -> None:
    engine = _engine(*grades, push=push)
    assert named_heads.hold(engine, replace(GATE, gate=gate), LANE, 9) == []
    engine.client.hset.assert_not_called()


@pytest.mark.feature("lab-named-head-keeps-mutation")
@pytest.mark.parametrize(
    ("kind", "outcome", "held"),
    [
        ("mutant", "dropped", True),
        ("stats", "dropped", True),
        ("mutant", "lost", False),
        ("mutant", "", False),
        ("test", "dropped", False),
    ],
)
def test_a_gate_head_is_held_again_only_while_its_whole_grade_lost_mutation_units(
    kind: str, outcome: str, held: bool
) -> None:
    engine = _engine(WHOLE, state=_units(kind, outcome))
    assert bool(named_heads.hold(engine, GATE, LANE, 9)) is held
    assert engine.client.hset.called is held


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_a_second_whole_grade_with_every_result_holds_the_head_no_third_time() -> None:
    engine = _engine(WHOLE, {**WHOLE, "run": "whole-2"})
    states = {"whole": _units(outcome="dropped"), "whole-2": _units()}
    engine.grade.side_effect = states.get
    assert named_heads.hold(engine, GATE, LANE, 9) == []


@pytest.mark.feature("lab-named-head-keeps-mutation")
@pytest.mark.parametrize("name", [named_heads.field(REPO), f"{REPO}|dev|3|green|0000000000005|{HEAD}"])
def test_only_a_start_from_the_named_field_replaces_a_grade_that_lost_mutation_units(
    caplog: pytest.LogCaptureFixture, name: str
) -> None:
    lost = _units(outcome="dropped")
    replace_frame = Mock(return_value={"test:one": "job"})
    assert named_heads.again(_engine(state=lost), f"{REPO}|dev|3", "whole", replace_frame) is None
    assert named_heads.again(_engine(), name, "whole", replace_frame) is None
    replace_frame.assert_not_called()
    with patch.object(named_heads.retired_checks, "cancel", return_value=["cannot end unit of whole"]) as cancel:
        engine = _engine(state=lost)
        assert named_heads.again(engine, name, "whole", replace_frame) == {"test:one": "job"}
    engine.grade.assert_called_once_with("whole")
    cancel.assert_called_once_with(engine, "whole", "a gate run named the head after its mutation units were dropped")
    replace_frame.assert_called_once_with(lost)
    told = [record.getMessage() for record in caplog.records if record.name == LOGGER_NAME]
    assert told == ["cannot end unit of whole"]


@pytest.mark.feature("lab-named-head-keeps-mutation")
def test_only_a_gate_run_names_a_head_and_only_in_its_own_repository() -> None:
    client = fake_redis()
    engine = Mock(grades_of=Mock(return_value=[WHOLE]), grade=Mock(return_value=_units()), client=client)
    named_heads.hold(engine, PUSH, "dev", 9)
    named_heads.hold(engine, replace(GATE, gate=False), LANE, 9)
    assert not named_heads.named(client, REPO, HEAD)
    named_heads.hold(engine, GATE, LANE, 9)
    assert named_heads.named(client, REPO, HEAD)
    assert not named_heads.named(client, REPO, BASE)
    assert not named_heads.named(client, "other", HEAD)


@pytest.mark.feature("lab-gate-head-whole-grade-first")
def test_only_the_other_heads_of_the_same_repository_wait_behind_a_named_one() -> None:
    push, named = f"{REPO}|dev|3", named_heads.field(REPO)
    assert named_heads.waits_behind([push, named], push, REPO)
    assert not named_heads.waits_behind([push, named], named, REPO)
    assert not named_heads.waits_behind([push], push, REPO)
    assert not named_heads.waits_behind([push, named], "other|dev|3", "other")


def _green(repo: str) -> Head:
    return Head(HeadEvent("gate", repo, HEAD, BASE, "app", "green"), "", asked_ms=5)


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_green_head_is_held_with_the_reason_its_gate_gave() -> None:
    engine = _engine()
    assert named_heads.hold_green(engine, _green(REPO), 9) == [f"received {HEAD} on dev, its gate ended green"]
    assert json.loads(engine.client.hset.call_args.args[2])["since"] == 9
    assert engine.client.set.call_args.kwargs == {"px": FRESH_MS}


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_a_green_head_goes_before_the_heads_of_its_own_repository_only() -> None:
    client = fake_redis()
    engine = Mock(grades_of=Mock(return_value=[]), client=client)
    named_heads.hold(engine, PUSH, "dev", 9)
    named_heads.hold_green(engine, _green(REPO), 9)
    waiting = [name.decode() if isinstance(name, bytes) else name for name in client.hgetall(WAITING)]
    assert len(waiting) == 1
    assert named_heads.waits_behind(waiting, f"{REPO}|dev|3", REPO)
    assert not named_heads.waits_behind(waiting, "other|dev|3", "other")
