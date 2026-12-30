"""A lab unit runs too long past the limit of its kind, and a unit that hangs is named before it is stopped."""

import re
from collections.abc import Callable

import pytest

from scripts.ci_lab import requirements, unit_limits, worker
from scripts.feature_checks import lab_limit_per_kind, lab_oldest_unit_age
from scripts.swarm import fresh_proof
from tests.ci_lab.test_scheduler import HEAD_A, Run, plan, scrape, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
ALERT_HOLD_S = 900
SEEN_LATE_S = 120
CHAINED_S = 327
LONG_S = 957
HEALTHY_S = {"static": 135, "test": 156, "stats": 154, "mutant": 317}
SAMPLE = re.compile(r"^ci_lab_units_overdue(?:\{(.*)\})? (\S+)$", re.MULTILINE)


def named(run: Run, now_ms: int) -> list[str]:
    """The kinds the scrape names as running too long, with an empty name for a sample that names none."""
    found = SAMPLE.findall(scrape(run, now_ms))
    kinds = [re.search(r'kind="(\w+)"', labels) for labels, count in found if float(count) > 0]
    return [kind.group(1) if kind else "" for kind in kinds]


def leased(lab: Callable[..., Run], kind: str) -> Run:
    run = lab({HEAD_A: plan({"lint": (unit(1, kind),)})})
    run.push(HEAD_A)
    run.tick(1000)
    assert [grant.unit.kind for grant in run.lease(ttl_ms=10**7)] == [kind]
    return run


@pytest.mark.feature("lab-unit-limits")
@pytest.mark.parametrize("kind", sorted(requirements.MEMORY))
def test_a_unit_as_slow_as_the_slowest_twentieth_of_its_kind_is_healthy(lab: Callable[..., Run], kind: str) -> None:
    run = leased(lab, kind)
    assert named(run, 1000 + HEALTHY_S[kind] * 1000) == []


@pytest.mark.feature("lab-unit-limits")
@pytest.mark.parametrize("kind", sorted(requirements.MEMORY))
def test_a_unit_that_hangs_is_named_by_its_kind_before_its_time_limit_stops_it(
    lab: Callable[..., Run], kind: str
) -> None:
    run = leased(lab, kind)
    held_from = worker.UNIT_TIMEOUT_SECONDS - ALERT_HOLD_S - SEEN_LATE_S
    assert named(run, 1000 + int(held_from * 1000)) == [kind]


@pytest.mark.feature("lab-unit-limits")
def test_a_chain_of_units_keeps_a_kind_over_its_limit_and_its_oldest_unit_young(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": tuple(unit(number) for number in range(1, 5))})})
    run.push(HEAD_A)
    run.tick(1000)
    for start in range(1000, 1000 + 4 * CHAINED_S * 1000, CHAINED_S * 1000):
        run.lab.now = start
        [grant] = run.lease(ttl_ms=10**7)
        load = run.engine.load(start + CHAINED_S * 1000)
        assert (load.overdue, load.oldest) == ({"static": 1}, {"static": CHAINED_S})
        run.finish(grant, "passed")


@pytest.mark.feature("lab-unit-limits")
def test_one_long_unit_shows_its_whole_age_beside_younger_units(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1), unit(2)), "unit": (unit(3, "test"),)})})
    run.push(HEAD_A)
    run.tick(1000)
    assert len(run.lease(ttl_ms=10**7)) == 1
    run.lab.now = 1000 + CHAINED_S * 1000
    assert len(run.lease(slots=2, ttl_ms=10**7)) == 2
    load = run.engine.load(1000 + LONG_S * 1000)
    assert load.oldest == {"static": LONG_S, "test": LONG_S - CHAINED_S}


@pytest.mark.feature("lab-unit-limits")
def test_a_lease_with_no_stored_start_has_no_age() -> None:
    leased = {"unit:static:a": (1, 0), "unit:static:b": (1, 5000), "unit:test:c": (1, 0)}
    assert unit_limits.oldest(leased, 9000) == {"static": 4.0}


@pytest.mark.feature("lab-unit-limits")
def test_the_fresh_session_check_refuses_one_limit_for_every_kind_and_a_limit_past_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["lab-limit-per-kind"]
    assert check is lab_limit_per_kind.named
    assert check()
    for takes in (unit_limits.Takes(15, 30), unit_limits.Takes(300, 600)):
        monkeypatch.setattr(unit_limits, "TAKES", dict.fromkeys(requirements.MEMORY, takes))
        assert not check()


@pytest.mark.feature("lab-unit-limits")
def test_the_fresh_session_check_refuses_an_age_that_a_chain_adds_up(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-oldest-unit-age"]
    assert check is lab_oldest_unit_age.told
    assert check()

    def since_the_first(leased: object, now_ms: int) -> dict[str, float]:
        return {"static": (now_ms - 1000) / 1000}

    monkeypatch.setattr(unit_limits, "oldest", since_the_first)
    assert not check()
