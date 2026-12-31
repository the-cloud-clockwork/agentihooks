from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.swarm import status
from scripts.swarm.store import AgentRecord, RedisStore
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
    store, _ = saved
    cases = (("declared", "eng", "specialist"), ("seat", "slave", "specialist"), ("fallback", "expert", ""))
    names = {}
    for number, (key, lane, profile) in enumerate(cases, start=1):
        name = store.next_name("sw", lane, 2000 + number)
        names[key] = store.start_execution(
            "sw", AgentRecord(name, lane, "", profile=profile, seat=f"{lane}-{number + 4}@sw")
        ).name
    monkeypatch.setattr(status.HerdrRuntime, "live_names", lambda self: set(names.values()))

    report = status.status_report(store, "sw", {"tasks": []}, found=[])

    classes = {agent["name"]: agent["agent_class"] for agent in report["agents"]}
    assert {key: classes[name] for key, name in names.items()} == {
        "declared": "expert",
        "seat": "slave",
        "fallback": "expert",
    }
