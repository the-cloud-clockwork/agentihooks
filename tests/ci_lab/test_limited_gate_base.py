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


@pytest.mark.feature("lab-limited-gate-base-waits")
def test_the_registered_check_passes_on_the_installed_lab() -> None:
    from scripts.feature_checks import lab_limited_gate_base
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["lab-limited-gate-base-waits"] is lab_limited_gate_base.waits
    assert lab_limited_gate_base.waits() is True


@pytest.mark.feature("lab-limited-gate-base-waits")
@pytest.mark.parametrize("broken", ["intake", "stored-deadline", "retry", "deadline", "budget", "failure-limit"])
def test_the_registered_check_rejects_lost_limits_and_failure_budgets(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from scripts.ci_lab import head_bases, manifests
    from scripts.feature_checks import lab_limited_gate_base

    if broken == "intake":
        monkeypatch.setattr(head_bases, "resolved", lambda request, bases, actions: request)
    elif broken == "stored-deadline":
        waiting = head_bases.waiting

        def dropped(
            request: scheduler.GradeRequest, bases: head_bases.Bases, actions: list[str], now_ms: int
        ) -> tuple[scheduler.GradeRequest | None, dict[str, int]]:
            resolved, _ = waiting(request, bases, actions, now_ms)
            return resolved, {}

        monkeypatch.setattr(head_bases, "waiting", dropped)
    elif broken == "retry":
        original = head_bases.read_again

        def counted(request: scheduler.GradeRequest, bases: head_bases.Bases) -> scheduler.GradeRequest:
            try:
                return original(request, bases)
            except manifests.FetchLimited as error:
                raise head_bases.BaseUnread(str(error)) from error

        monkeypatch.setattr(head_bases, "read_again", counted)
    elif broken == "deadline":
        monkeypatch.setattr(scheduler, "limit_of", lambda error, now_ms: {"limited_ms": now_ms + 30_000})
    elif broken == "budget":
        monkeypatch.setattr(scheduler, "limit_of", lambda error, now_ms: {})
    else:
        monkeypatch.setattr(scheduler, "UNANSWERED_FETCHES", 11)
    assert lab_limited_gate_base.waits() is False
