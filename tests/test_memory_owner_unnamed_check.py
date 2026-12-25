"""The fresh session check that session memory shows a session whose events name no project to its owner alone."""

from collections.abc import Container
from typing import Any

import pytest

from hooks.memory import search
from hooks.memory.api import records
from hooks.memory.api.ingest import Grant, owned
from scripts.feature_checks import memory_owner_unnamed
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

OUTSIDE_RULE = "e.project_id NOT IN (SELECT value FROM json_each(?))"


def _project_demanded(session_uid: str, named: bool, grant: Grant, asked: Container[str]) -> bool:
    return bool(named) and owned(session_uid, grant.projects)


def _anyone(*_: Any) -> bool:
    return True


@pytest.mark.feature("memory-owner-finds-unnamed-session")
@pytest.mark.parametrize("module", [records, search])
@pytest.mark.parametrize("fault", ["", "hidden from its owner", "shown to a stranger", "outside project ignored"])
def test_the_unnamed_session_check_needs_the_owner_and_nobody_else(
    monkeypatch: pytest.MonkeyPatch, module: Any, fault: str
) -> None:
    query = "VISIBLE" if module is records else "SCOPED"
    if fault == "hidden from its owner":
        monkeypatch.setattr(module, "shown", _project_demanded)
    elif fault == "shown to a stranger":
        monkeypatch.setattr(module, "shown", _anyone)
    elif fault == "outside project ignored":
        assert OUTSIDE_RULE in getattr(module, query)
        monkeypatch.setattr(module, query, getattr(module, query).replace(OUTSIDE_RULE, "? IS NULL"))
    assert memory_owner_unnamed.owner_only() is not bool(fault)
    assert fresh_proof._observe("memory-owner-finds-unnamed") is not bool(fault)
