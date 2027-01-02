import importlib
import json
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path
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
    proof = importlib.import_module("scripts.feature_checks.hive_herdr_pod")
    hive = names.fresh(set())
    slug = naming.swarm_name("a1b2c3")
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
            response = {"id": "cli", "result": {"workspaces": state["workspaces"]}}
        else:
            response = {"id": "cli", "result": {"panes": state["panes"]}}
        return subprocess.CompletedProcess(command, state["returncode"], json.dumps(response), "")

    monkeypatch.setattr(proof, "run", run)
    return proof, state


@pytest.mark.feature("hive-herdr-fresh-inventory")
def test_fresh_check_requires_the_helper_and_both_worker_agent_inventories(monkeypatch: pytest.MonkeyPatch) -> None:
    proof, state = watching(monkeypatch)
    assert proof.live()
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
    assert not proof.live()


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
        proof.live()


@pytest.mark.feature("hive-herdr-fresh-inventory")
def test_shipped_contract_passes_without_live_settings_or_external_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    proof = importlib.import_module("scripts.feature_checks.hive_herdr_pod")
    for key in ("HIVE", "TARGET", "IDENTITY_FILE", "KNOWN_HOSTS_FILE"):
        monkeypatch.delenv(f"HIVE_HERDR_PROOF_{key}", raising=False)
    monkeypatch.setattr(proof, "run", Mock(side_effect=AssertionError("external command")))
    monkeypatch.setattr(proof, "connect", Mock(side_effect=AssertionError("live store")))
    assert proof.check()


@pytest.mark.feature("hive-herdr-fresh-inventory")
@pytest.mark.parametrize(
    ("file", "before", "after"),
    [
        ("templates/hive-herdr.yaml", "replicas: 1", "replicas: 2"),
        ("templates/hive-herdr.yaml", "cpu: 100m", "cpu: 200m"),
        ("templates/hive-herdr.yaml", "range $ordinal := until $members", "range $ordinal := until 1"),
        ("templates/worker-hive.yaml", "type: RollingUpdate", "type: OnDelete"),
        ("templates/worker-hive.yaml", "minAvailable: 1", "minAvailable: 0"),
    ],
)
def test_shipped_contract_rejects_lost_pod_and_worker_guarantees(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, file: str, before: str, after: str
) -> None:
    proof = importlib.import_module("scripts.feature_checks.hive_herdr_pod")
    chart = tmp_path / "chart"
    shutil.copytree(proof.CHART, chart)
    source = chart / file
    original = source.read_text()
    assert before in original
    source.write_text(original.replace(before, after))
    monkeypatch.setattr(proof, "CHART", chart)
    assert not proof.check()


@pytest.mark.feature("hive-herdr-fresh-inventory")
def test_shipped_contract_rejects_a_failed_worker_dropping_its_viewer(monkeypatch: pytest.MonkeyPatch) -> None:
    proof = importlib.import_module("scripts.feature_checks.hive_herdr_pod")
    collect = proof.hive_agents.collect

    def lose_held(*args: Any, **kwargs: Any) -> Any:
        active, _held = collect(*args, **kwargs)
        return active, set()

    monkeypatch.setattr(proof.hive_agents, "collect", lose_held)
    assert not proof.check()


@pytest.mark.feature("hive-herdr-fresh-inventory")
@pytest.mark.parametrize("fault", ["empty answer is broken", "pane stays unmarked"])
def test_shipped_contract_rejects_a_helper_that_fails_on_a_silent_herdr(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    proof = importlib.import_module("scripts.feature_checks.hive_herdr_pod")
    if fault == "empty answer is broken":
        monkeypatch.setattr(proof.hive_session, "response", lambda done, *_: json.loads(done.stdout)["result"])
    else:
        monkeypatch.setattr(proof.hive_view.Projection, "_report", lambda *_: None)
    assert not proof.check()
