from importlib import import_module

import pytest

from hooks.context.injection_budget import units
from scripts.profiles import doctrine_check

LIMITS = {
    "kernel": 12_000,
    "role": 4_000,
    "trigger": 2_000,
    "digest": 400,
    "section_soft": 8_000,
    "skill_description": 1_024,
    "instructions": 2_000,
    "instructions_head": 512,
}


@pytest.mark.feature("doctrine-shared-budgets")
def test_existing_checker_keeps_its_advisory_limits_and_opening_name() -> None:
    assert doctrine_check.BUDGETS == {
        name: LIMITS[name] for name in ("kernel", "role", "trigger", "digest", "instructions")
    } | {"opening": 512}


@pytest.mark.parametrize(("kind", "limit"), LIMITS.items())
@pytest.mark.feature("doctrine-shared-budgets")
def test_every_named_limit_accepts_its_boundary_and_reports_overflow(kind: str, limit: int) -> None:
    budget = import_module("hooks.doctrine.budget")
    assert getattr(budget, kind.upper()) == limit
    assert budget.measure(kind, "x" * limit) is None
    violation = budget.measure(kind, "x" * (limit + 1))
    assert isinstance(violation, budget.Violation)
    assert (violation.kind, violation.actual, violation.limit) == (kind, limit + 1, limit)


@pytest.mark.parametrize(("kind", "limit"), LIMITS.items())
@pytest.mark.feature("doctrine-shared-budgets")
def test_measure_uses_injection_budget_units(kind: str, limit: int) -> None:
    budget = import_module("hooks.doctrine.budget")
    text = "😀" * (limit // 2) + "x"
    assert len(text) <= limit < units(text)
    assert budget.measure(kind, text).actual == units(text)


@pytest.mark.feature("doctrine-shared-budgets")
def test_section_alias_uses_the_soft_limit_and_unknown_kinds_fail() -> None:
    budget = import_module("hooks.doctrine.budget")
    assert budget.measure("section", "x" * 8_000) is None
    assert budget.measure("section", "x" * 8_001).limit == 8_000
    with pytest.raises(KeyError):
        budget.measure("unknown", "text")
