from dataclasses import replace
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.swarm import status
from scripts.swarm.store import RedisStore
from tests.swarm.test_status_capabilities import saved

__all__ = ["saved"]


@pytest.mark.feature("capacity-expert-slave-classes")
def test_status_exposes_declared_classes_and_keeps_slave_seat_identity(
    saved: tuple[RedisStore, dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "bundle" / "profiles" / "specialist" / "profile.yml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("name: specialist\notel:\n  agent_class: expert\n")
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path / "bundle")}})
    store, names = saved
    cases = (("claude", "eng", "specialist"), ("push", "slave", "specialist"), ("legacy", "expert", ""))
    for key, lane, profile in cases:
        agent = next(agent for agent in store.agents("sw") if agent.name == names[key])
        assert agent is not None
        store.put_agent("sw", replace(agent, lane=lane, profile=profile))

    report = status.status_report(store, "sw", {"tasks": []}, found=[])

    classes = {agent["name"]: agent["agent_class"] for agent in report["agents"]}
    assert {key: classes[name] for key, name in names.items()} == {
        "claude": "expert",
        "push": "slave",
        "legacy": "expert",
        "unknown": "ci",
    }
