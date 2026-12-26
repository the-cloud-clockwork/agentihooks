"""A lab unit runs too long past the limit of its kind, and a unit that hangs is named before it is stopped."""

import re
from collections.abc import Callable

import pytest

from scripts.ci_lab import requirements, worker
from tests.ci_lab.test_scheduler import HEAD_A, Run, plan, scrape, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
ALERT_HOLD_S = 900
SEEN_LATE_S = 120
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
