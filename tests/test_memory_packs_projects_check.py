"""The fresh session check that stored packs and lessons are kept per owner and ask for every project behind them."""

import pytest

from hooks.memory import revocation
from scripts.feature_checks import memory_packs_projects
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("memory-packs-and-lessons-kept-per-owner")
@pytest.mark.parametrize("fault", ["", "named projects ignored", "one entry per name", "nobody can read"])
def test_the_packs_and_lessons_check_needs_entries_apart_and_every_project_asked(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "named projects ignored":
        monkeypatch.setattr(revocation, "NAMED", f"{revocation.NAMED} AND 1 = 0")
    elif fault == "one entry per name":
        monkeypatch.setattr(revocation, "_owners", lambda sessions: '["probe/first"]')
    elif fault == "nobody can read":
        monkeypatch.setattr(revocation, "_owners", lambda sessions: '["probe/nobody"]')
    assert memory_packs_projects.kept_apart() is not bool(fault)
    assert fresh_proof._observe("memory-packs-kept-per-owner") is not bool(fault)
