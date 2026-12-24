"""Swarm health names each front door skill a live agent's home was rendered without."""

from typing import Any

import pytest

from scripts.swarm.health import compute as health_compute
from scripts.swarm.health.findings import Finding, Limits

pytestmark = pytest.mark.unit


def _agent(name: str, profile: str, missing: dict[str, str] | None, state: str = "working") -> dict[str, Any]:
    validation = {"state": "validated", "profile": profile, "home": "/h", "skills": ["handoff"]}
    if missing is not None:
        validation["missing_skills"] = missing
    return {"name": name, "lane": "eng", "state": state, "profile_decision": {"validation": validation}}


def _found(*agents: dict[str, Any]) -> list[Finding]:
    ledger = {"tasks": [], "_meta": {"events": []}, "review_rounds": {}}
    snapshot = health_compute.Snapshot(ledger, list(agents), {}, Limits(), frozenset(), frozenset(), {}, [])
    return health_compute.compute(health_compute.compact(snapshot))


@pytest.mark.feature("swarm-missing-skill-finding")
def test_one_finding_per_missing_skill_names_its_profiles_agents_and_nearest_match() -> None:
    lost = {"fold-tasks": "fold-notes"}
    found = _found(
        _agent("master@a-1", "master", lost),
        _agent("dispatcher@a-2", "dispatcher", {**lost, "old-skill": "none"}),
        _agent("engineer@a-3", "engineer", None),
    )

    assert [f.id for f in found] == ["missing-skill/fold-tasks", "missing-skill/old-skill"]
    assert found[0].summary == "profiles dispatcher, master name the skill fold-tasks, which nobody ships"
    assert found[0].evidence == ("nearest: fold-notes", "agents dispatcher@a-2, master@a-1")
    assert found[0].measure == 2
    assert found[1].summary == "profiles dispatcher name the skill old-skill, which nobody ships"


@pytest.mark.feature("swarm-missing-skill-finding")
@pytest.mark.parametrize("state", ["finished", "ended"])
def test_an_agent_that_is_gone_raises_no_missing_skill_finding(state: str) -> None:
    assert _found(_agent("master@a-1", "master", {"fold-tasks": "none"}, state)) == []


@pytest.mark.feature("swarm-missing-skill-finding")
def test_an_agent_with_no_validation_raises_no_missing_skill_finding() -> None:
    bare = {"name": "engineer@a-3", "lane": "eng", "state": "working", "profile_decision": {}}
    assert _found(bare, {**bare, "profile_decision": {"validation": {}}}) == []
