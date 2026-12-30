import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from hooks import hook_manager
from hooks.context import account_sessions, agent_class, broadcast, profile_chain

REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "bundle"
    (root / "profiles").mkdir(parents=True)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(root)}})
    return root


def write(manifest: Path, data: object) -> Path:
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(yaml.safe_dump(data))
    return manifest


def profile(bundle: Path, name: str, **fields: Any) -> None:
    write(bundle / "profiles" / name / "profile.yml", {"name": name, **fields})


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("name", ["engineer", "tax-runner", "video-director", "h2"])
def test_a_manifest_declares_its_class_under_otel(tmp_path: Path, name: str) -> None:
    manifest = write(tmp_path / "profile.yml", {"otel": {"agent_class": name}})
    assert agent_class.declared(manifest) == name
    assert agent_class.problem(manifest) == ""


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"name": "x"}, "declares no otel.agent_class"),
        ({"otel": {"enabled": True}}, "declares no otel.agent_class"),
        ({"otel": ["agent_class"]}, "declares no otel.agent_class"),
        (["agent_class"], "declares no otel.agent_class"),
        ({"agent_class": "engineer"}, "declares no otel.agent_class"),
        ({"otel": {"agent_class": "Tax_Runner"}}, "'Tax_Runner' is not lowercase words joined by dashes"),
        ({"otel": {"agent_class": "tax-"}}, "'tax-' is not lowercase words joined by dashes"),
        ({"otel": {"agent_class": 7}}, "7 is not lowercase words joined by dashes"),
        ({"otel": {"agent_class": "unclassified"}}, "'unclassified' names an agent without a class"),
    ],
)
def test_a_missing_or_malformed_class_is_told_and_counts_as_none(tmp_path: Path, data: object, reason: str) -> None:
    manifest = write(tmp_path / "profile.yml", data)
    assert reason in agent_class.problem(manifest)
    assert agent_class.declared(manifest) == ""


@pytest.mark.feature("agent-class-count")
def test_an_unreadable_manifest_declares_no_class(tmp_path: Path) -> None:
    broken = tmp_path / "profile.yml"
    broken.write_text("otel: {agent_class: [")
    assert agent_class.declared(broken) == ""
    assert agent_class.declared(tmp_path / "absent.yml") == ""


@pytest.mark.feature("agent-class-count")
def test_an_overlay_is_no_agent_and_declares_no_class(tmp_path: Path) -> None:
    overlay = {"kind": "overlay", "wears": ["engineer"]}
    assert agent_class.problem(write(tmp_path / "bare.yml", overlay)) == ""
    classed = write(tmp_path / "classed.yml", {**overlay, "otel": {"agent_class": "engineer"}})
    assert "an overlay is no agent" in agent_class.problem(classed)


@pytest.mark.feature("agent-class-count")
def test_every_profile_agentihooks_ships_declares_its_class() -> None:
    manifests = sorted((REPOSITORY / "profiles").rglob("profile.yml"))
    assert manifests
    assert {str(m.relative_to(REPOSITORY)): p for m in manifests if (p := agent_class.problem(m))} == {}


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("seat", ["master", "slave"])
def test_a_master_or_slave_seat_is_its_seat_whatever_profile_it_wears(bundle: Path, seat: str) -> None:
    profile(bundle, "anton", otel={"agent_class": "anton"})
    assert agent_class.of_agent(seat, "anton") == seat


@pytest.mark.feature("agent-class-count")
def test_a_swarm_agent_has_the_class_of_its_profile_else_the_name_of_its_lane(bundle: Path) -> None:
    profile(bundle, "frontend", otel={"agent_class": "frontend"})
    profile(bundle, "bare")
    assert agent_class.of_agent("eng", "frontend") == "frontend"
    assert agent_class.of_agent("eng", "bare") == "engineer"
    assert agent_class.of_agent("ci", "gone") == "ci"
    assert agent_class.of_agent("plan", "") == "planner"
    assert agent_class.of_agent("", "") == "unclassified"


@pytest.mark.feature("agent-class-count")
def test_the_class_of_a_lane_alone_reads_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_chain, "read_state", lambda: pytest.fail("the state was read"))
    assert [agent_class.of_agent(lane, "") for lane in ("eng", "master", "")] == ["engineer", "master", "unclassified"]


@pytest.mark.feature("agent-class-count")
def test_a_role_with_no_bundle_profile_takes_the_class_of_the_package_role(bundle: Path) -> None:
    assert agent_class.of_agent("ci", "cicd") == "ci"
    assert agent_class.of_agent("eng", "qa") == "qa"


@pytest.mark.feature("agent-class-count")
def test_the_first_profile_of_a_chain_that_declares_a_class_counts_and_a_parent_never_does(bundle: Path) -> None:
    profile(bundle, "base", otel={"agent_class": "base"})
    profile(bundle, "anton", extends=["base"], otel={"agent_class": "anton"})
    profile(bundle, "brain")
    profile(bundle, "child", extends=["base"])
    assert agent_class.of_agent("", "anton,brain") == "anton"
    assert agent_class.of_agent("", "brain, anton") == "anton"
    assert agent_class.of_agent("", "child") == "unclassified"


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("parent", [None, "extends: [", "- a list", "extends: 7"])
def test_a_chain_that_cannot_be_resolved_gives_no_class(bundle: Path, parent: str | None) -> None:
    profile(bundle, "lost", extends=["parent"], otel={"agent_class": "lost"})
    if parent is not None:
        (bundle / "profiles" / "parent").mkdir()
        (bundle / "profiles" / "parent" / "profile.yml").write_text(parent)
    assert agent_class.of_agent("", "lost") == "unclassified"


@pytest.mark.feature("agent-class-count")
def test_an_agent_started_in_its_package_has_the_class_of_the_package(bundle: Path, tmp_path: Path) -> None:
    profile(bundle, "anton", otel={"agent_class": "anton"})
    agent = tmp_path / "hub" / "agents" / "tax_runner"
    write(agent / "package" / "command.yml", {"name": "tax_runner", "otel": {"agent_class": "tax-runner"}})
    scripts = agent / "package" / "scripts"
    scripts.mkdir()
    environ = {"AGENTIHOOKS_PROFILE": "anton"}
    for folder in (agent, agent / "package", scripts):
        assert agent_class.of_session(environ, str(folder)) == "tax-runner"
    assert agent_class.of_session(environ, str(tmp_path / "hub")) == "anton"
    seated = {"AGENTIHOOKS_PROFILE": "engineer", "AGENTIHOOKS_SWARM_LANE": "eng"}
    assert agent_class.of_session(seated, str(scripts)) == "engineer"


@pytest.mark.feature("agent-class-count")
def test_a_package_without_a_class_leaves_the_session_to_its_profile(bundle: Path, tmp_path: Path) -> None:
    profile(bundle, "anton", otel={"agent_class": "anton"})
    write(tmp_path / "agent" / "command.yml", {"name": "agent"})
    assert agent_class.of_session({"AGENTIHOOKS_PROFILE": "anton"}, str(tmp_path / "agent")) == "anton"


@pytest.mark.feature("agent-class-count")
def test_a_session_with_no_profile_of_its_own_has_the_class_of_the_installed_one(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile(bundle, "anton", otel={"agent_class": "anton"})
    assert agent_class.of_session({}, "") == "unclassified"
    monkeypatch.setattr(profile_chain, "active_profile", lambda state: "anton,brain")
    assert agent_class.of_session({}, "") == "anton"


@pytest.mark.feature("agent-class-count")
def test_a_swarm_agent_with_no_profile_of_its_own_is_its_lane_and_not_the_installed_profile(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile(bundle, "anton", otel={"agent_class": "anton"})
    monkeypatch.setattr(profile_chain, "active_profile", lambda state: "anton,brain")
    assert agent_class.of_session({"AGENTIHOOKS_SWARM_LANE": "eng"}, "") == "engineer"


@pytest.mark.feature("agent-class-count")
def test_a_session_start_keeps_the_class_in_the_session_list_and_a_sub_agent_has_none(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    write(tmp_path / "publisher" / "command.yml", {"otel": {"agent_class": "publisher"}})
    monkeypatch.setattr(account_sessions, "agent_pid", os.getpid)
    monkeypatch.chdir(tmp_path / "publisher")
    payload = {"cwd": str(tmp_path)}
    hook_manager._register_broadcast_session(payload, "agent")
    hook_manager._register_broadcast_session(payload, "sub-agent", subagent=True)
    assert broadcast.session_status("agent")["agent_class"] == "publisher"
    assert broadcast.session_status("sub-agent")["agent_class"] == ""
