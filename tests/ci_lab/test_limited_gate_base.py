import json

import pytest

from scripts.ci_lab import scheduler
from scripts.github_app import GitAuthRefused
from tests.ci_lab.test_gate_head import gate, released
from tests.ci_lab.test_promotion_gate import Engine, Origin
from tests.ci_lab.test_promotion_gate import engine as engine
from tests.ci_lab.test_scheduler import origin as origin


def answers(monkeypatch: pytest.MonkeyPatch, errors: list[Exception]) -> list[str]:
    asked: list[str] = []
    original = scheduler.MirrorExpander.gate_base

    def read(self: scheduler.MirrorExpander, repo: str, head: str, named: str) -> str:
        asked.append(head)
        if errors:
            raise errors.pop(0)
        return original(self, repo, head, named)

    monkeypatch.setattr(scheduler.MirrorExpander, "gate_base", read)
    return asked


@pytest.mark.feature("lab-limited-gate-base-waits")
@pytest.mark.parametrize("intake", [True, False], ids=["intake", "retry"])
@pytest.mark.parametrize("status", [403, 429])
def test_a_limited_gate_base_waits_through_restart_without_early_reads(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, intake: bool, status: int
) -> None:
    promoted, head = released(origin[0])
    engine.quiet_ms = 500
    errors: list[Exception] = [] if intake else [GitAuthRefused("no token")]
    errors.append(GitAuthRefused("limited token", status, limited_until=121))
    asked = answers(monkeypatch, errors)
    lab, inbox = engine.start()
    inbox.pending.append(gate(origin[0], head))
    lab.tick(1000)
    if not intake:
        lab.tick(1600)
    count = 1 if intake else 2
    assert asked == [head] * count
    [raw] = engine.client.hgetall(scheduler.WAITING).values()
    waiting = json.loads(raw)
    assert waiting["limited_ms"] == 121_000
    assert waiting.get("unanswered", 0) == 0
    successor, _ = engine.start()
    for now in (2000, 31_000, 61_000, 91_000, 120_999):
        successor.tick(now)
        assert asked == [head] * count
        assert engine.runs() == []
    successor.tick(121_000)
    assert asked == [head] * (count + 1)
    [run] = engine.runs()
    grade = successor.grade(run)
    assert grade is not None
    assert (grade.head, grade.base) == (head, promoted)
    assert engine.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-limited-gate-base-waits")
def test_more_than_ten_gate_base_limits_do_not_refuse_the_head(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    promoted, head = released(origin[0])
    engine.quiet_ms = 500
    limits = 2 * scheduler.UNANSWERED_FETCHES
    errors: list[Exception] = [GitAuthRefused("no token")]
    errors.extend(GitAuthRefused("limited token", 429, 62 + 60 * number) for number in range(limits))
    asked = answers(monkeypatch, errors)
    lab, inbox = engine.start()
    inbox.pending.append(gate(origin[0], head))
    lab.tick(1000)
    for number in range(limits):
        lab.tick(2000 + 60_000 * number)
        [raw] = engine.client.hgetall(scheduler.WAITING).values()
        assert json.loads(raw).get("unanswered", 0) == 0
        assert len(asked) == number + 2
        lab.tick(61_999 + 60_000 * number)
        assert len(asked) == number + 2
    lab.tick(2000 + 60_000 * limits)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base) == (head, promoted)
    assert len(asked) == limits + 2


@pytest.mark.feature("lab-limited-gate-base-waits")
def test_ten_true_gate_base_failures_refuse_with_limits_between_them(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, head = released(origin[0])
    engine.quiet_ms = 500
    errors: list[Exception] = [GitAuthRefused("no token")]
    for number in range(2 * scheduler.UNANSWERED_FETCHES):
        errors.append(
            GitAuthRefused("no token") if number % 2 else GitAuthRefused("limited token", 403, 62 + 60 * number)
        )
    asked = answers(monkeypatch, errors)
    lab, inbox = engine.start()
    inbox.pending.append(gate(origin[0], head))
    lab.tick(1000)
    actions: list[str] = []
    for number in range(2 * scheduler.UNANSWERED_FETCHES):
        assert engine.client.hlen(scheduler.WAITING) == 1
        actions = lab.tick(2000 + 60_000 * number)
        assert len(asked) == number + 2
        if number < 2 * scheduler.UNANSWERED_FETCHES - 1:
            [raw] = engine.client.hgetall(scheduler.WAITING).values()
            assert json.loads(raw).get("unanswered", 0) == (number + 1) // 2
    assert engine.client.hgetall(scheduler.WAITING) == {}
    assert engine.runs() == []
    [refused] = [line for line in actions if line.startswith(f"cannot expand {head}")]
    assert "10 fetches in a row got no answer or a server error" in refused
    assert "no token" in refused
    lab.tick(2000 + 60_000 * (2 * scheduler.UNANSWERED_FETCHES))
    assert len(asked) == 1 + 2 * scheduler.UNANSWERED_FETCHES
