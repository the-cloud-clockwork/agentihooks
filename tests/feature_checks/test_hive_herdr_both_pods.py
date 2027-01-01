import importlib
import json
import subprocess
import time
from dataclasses import replace
from types import ModuleType
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import names
from scripts.swarm import naming
from scripts.swarm.lab_start_check import CannotTell
from scripts.swarm.store import AgentRecord
from scripts.swarm_v2.herdr.hive_agents import identity


def watching(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, dict[str, Any]]:
    proof = importlib.import_module("scripts.feature_checks.registered.hive_herdr_both_pods")
    hive = names.fresh(set())
    slug = naming.swarm_name("herdr proof")
    agents = [
        AgentRecord(
            name=naming.build("engineer", "a1b2c3", number + 1),
            lane="eng",
            task="proof",
            hive=hive,
            member=f"{hive}-{number}",
            pane_id=f"source-{number}",
            harness="codex" if number else "claude",
            execution_id=f"execution-{number}",
        )
        for number in range(2)
    ]
    workers = {
        agent.member: {
            "heartbeat_at": int(time.time() * 1000),
            "terminal_target": f"ssh://worker@{agent.member}:2222",
        }
        for agent in agents
    }
    state: dict[str, Any] = {
        "hive": hive,
        "slug": slug,
        "agents": agents,
        "server": {"running": True, "compatible": True},
        "workspaces": [{"label": hive, "workspace_id": "hive-workspace"}],
        "panes": [{"tokens": {"hive_agent": identity(slug, agent)}, "agent": agent.harness} for agent in agents],
        "commands": [],
        "returncode": 0,
    }
    store = Mock()
    store.slugs.return_value = [slug]
    store.agents.side_effect = lambda _: state["agents"]
    monkeypatch.setenv("HIVE_HERDR_PROOF_HIVE", hive)
    monkeypatch.setenv("HIVE_HERDR_PROOF_TARGET", "ssh://worker@helper:2222")
    monkeypatch.setenv("HIVE_HERDR_PROOF_IDENTITY_FILE", "/proof/operator-key")
    monkeypatch.setenv("HIVE_HERDR_PROOF_KNOWN_HOSTS_FILE", "/proof/known-hosts")
    monkeypatch.setattr(proof, "connect", lambda: store)
    monkeypatch.setattr(proof.registry, "hives", lambda _: [{"id": hive, "name": hive, "members": workers}])
    monkeypatch.setattr(proof.registry, "live_members", lambda *_: workers)

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        state["commands"].append(command)
        asked = command[-1]
        if "status server" in asked:
            response = state["server"]
        elif "workspace list" in asked:
            response = {"workspaces": state["workspaces"]}
        else:
            response = {"panes": state["panes"]}
        return subprocess.CompletedProcess(command, state["returncode"], json.dumps(response), "")

    monkeypatch.setattr(proof, "run", run)
    return proof, state


@pytest.mark.feature("hive-herdr-fresh-inventory")
def test_fresh_check_requires_the_helper_and_both_worker_agent_inventories(monkeypatch: pytest.MonkeyPatch) -> None:
    proof, state = watching(monkeypatch)
    assert proof.check()
    assert len(state["commands"]) == 3
    for command in state["commands"]:
        assert "StrictHostKeyChecking=yes" in command
        assert "ForwardAgent=no" in command
        assert "IdentitiesOnly=yes" in command
        assert "/proof/operator-key" in command
        assert "UserKnownHostsFile=/proof/known-hosts" in command
        assert command[-2] == "ssh://worker@helper:2222"
    assert state["commands"][-1][-1] == "herdr --session default pane list --workspace hive-workspace"


@pytest.mark.feature("hive-herdr-fresh-inventory")
@pytest.mark.parametrize("fault", ["server", "ssh", "workspace", "pane", "kind", "duplicate", "ended", "worker"])
def test_fresh_check_rejects_an_unavailable_or_incomplete_helper(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    proof, state = watching(monkeypatch)
    if fault == "server":
        state["server"]["running"] = False
    elif fault == "ssh":
        state["returncode"] = 255
    elif fault == "workspace":
        state["workspaces"][0]["label"] = names.fresh({state["hive"]})
    elif fault == "pane":
        state["panes"].pop()
    elif fault == "kind":
        state["panes"][1]["agent"] = "claude"
    elif fault == "duplicate":
        state["panes"].append(state["panes"][0])
    elif fault == "ended":
        state["agents"].append(replace(state["agents"][0], state="ended", execution_id="ended-life"))
        state["panes"].append(
            {"tokens": {"hive_agent": identity(state["slug"], state["agents"][-1])}, "agent": "claude"}
        )
    else:
        monkeypatch.setenv("HIVE_HERDR_PROOF_TARGET", f"ssh://worker@{state['hive']}-0:2222")
    assert not proof.check()


@pytest.mark.feature("hive-herdr-fresh-inventory")
@pytest.mark.parametrize("missing", ["configuration", "second worker"])
def test_fresh_check_reports_missing_live_proof_instead_of_passing(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    proof, state = watching(monkeypatch)
    if missing == "configuration":
        monkeypatch.delenv("HIVE_HERDR_PROOF_TARGET")
    else:
        state["agents"].pop()
    with pytest.raises(CannotTell):
        proof.check()
