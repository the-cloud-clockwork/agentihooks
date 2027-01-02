import json
import os
import shlex
import subprocess
import time
from pathlib import Path
from subprocess import run
from typing import Any, cast
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import yaml

from scripts.hive import machine, names, registry
from scripts.hive.auth import HiveError
from scripts.swarm import naming
from scripts.swarm.lab_start_check import CannotTell
from scripts.swarm.store import AgentRecord, connect
from scripts.swarm_v2.herdr import hive_agents, hive_session, hive_view

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-swarm"


def configuration() -> tuple[str, str, str, str]:
    values = tuple(
        os.environ.get(f"HIVE_HERDR_PROOF_{key}", "") for key in ("HIVE", "TARGET", "IDENTITY_FILE", "KNOWN_HOSTS_FILE")
    )
    hive, target, identity, hosts = values
    if not all(values) or not names.valid(hive) or not machine.terminal_target(target):
        raise CannotTell("the helper proof needs its hive, SSH target and trusted key file references")
    return hive, target, identity, hosts


def inventory(hive: str, target: str) -> dict[str, str]:
    store = connect()
    record = next((row for row in registry.hives(store.redis) if row["name"] == hive), None)
    if record is None:
        raise CannotTell("the requested hive has no live registry record")
    live = registry.live_members(record, int(time.time() * 1000))
    workers = cast(dict[str, dict[str, Any]], record.get("members", {}))
    host = urlsplit(target).hostname
    if any(
        urlsplit(machine.terminal_target(row.get("terminal_target", ""))).hostname == host for row in workers.values()
    ):
        return {}
    rows: list[tuple[str, AgentRecord]] = [
        (slug, agent)
        for slug in store.slugs()
        for agent in store.agents(slug)
        if agent.hive in {hive, record["id"]} and agent.state not in hive_agents.ENDED
    ]
    if {machine.pod_ordinal(agent.member) for _, agent in rows if agent.member in live} != {"0", "1"}:
        raise CannotTell("live agents on both worker pods are required for the helper proof")
    return {hive_agents.identity(slug, agent): agent.harness for slug, agent in rows}


def query(command: list[str], args: list[str]) -> dict[str, Any]:
    done = run(
        [*command, shlex.join(["herdr", "--session", "default", *args])],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if done.returncode:
        raise ValueError("the helper did not answer its read-only inventory request")
    result = json.loads(done.stdout)
    if not isinstance(result, dict):
        raise ValueError("the helper inventory is not an object")
    reply = cast(dict[str, Any], result)
    return reply.get("result", reply)


def live() -> bool:
    hive, target, identity, hosts = configuration()
    expected = inventory(hive, target)
    if not expected:
        return False
    command = hive_session.ssh(target, identity, hosts)
    try:
        server = query(command, ["status", "server", "--json"])
        if not server.get("running") or server.get("compatible") is False:
            return False
        workspaces = query(command, ["workspace", "list"])["workspaces"]
        if len(workspaces) != 1 or workspaces[0]["label"] != hive:
            return False
        panes = query(command, ["pane", "list", "--workspace", workspaces[0]["workspace_id"]])["panes"]
        shown = {pane.get("tokens", {}).get("hive_agent"): pane.get("agent") for pane in panes}
        return len(panes) == len(expected) and shown == expected
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def chart_contract() -> bool:
    helper = (CHART / "templates/hive-herdr.yaml").read_text()
    worker = (CHART / "templates/worker-hive.yaml").read_text()
    defaults = yaml.safe_load((CHART / "values.yaml").read_text())
    helper_parts = (
        "kind: Deployment",
        "replicas: 1",
        "cpu: 100m",
        "(mul (int $workers.maxAgents) (int $perAgent.request))",
        "(mul (int $workers.maxAgents) (int $perAgent.limit))",
        "range $ordinal := until $members",
        "set $targets (toString $ordinal)",
        "HIVE_HERDR_TARGETS",
        "value: {{ toJson $targets | quote }}",
        'image: {{ include "swarm.hiveImage"',
        "secretName: {{ $server }}",
    )
    worker_parts = ("kind: PodDisruptionBudget", "minAvailable: 1", "type: RollingUpdate")
    return (
        defaults["workers"]["herdr"]["enabled"] is False
        and all(part in helper for part in helper_parts)
        and all(part in worker for part in worker_parts)
        and "hive-herdr" not in worker
    )


def projection_contract() -> bool:
    hive = names.fresh(set())
    slug = hive
    rows = [
        AgentRecord(
            name=naming.build("engineer", "a1b2c3", ordinal + 1),
            lane="eng",
            task="proof",
            hive=hive,
            member=f"{hive}-{ordinal}",
            pane_id=f"source-{ordinal}",
            execution_id=f"life-{ordinal}",
        )
        for ordinal in range(2)
    ]
    targets = {str(ordinal): f"ssh://worker@{row.member}:2222" for ordinal, row in enumerate(rows)}
    members = {row.member: {"heartbeat_at": int(time.time() * 1000)} for row in rows}
    store = Mock()
    store.slugs.return_value, store.agents.return_value = [slug], rows
    failed = False

    def read(target: str) -> list[dict[str, Any]]:
        if failed and target == targets["0"]:
            raise OSError("worker unavailable")
        ordinal = next(ordinal for ordinal, endpoint in targets.items() if endpoint == target)
        return [
            {
                "pane_id": f"source-{ordinal}",
                "terminal_id": f"terminal-{ordinal}",
                "agent": "codex",
                "agent_status": "working",
            }
        ]

    with (
        patch.object(registry, "hives", return_value=[{"id": hive, "name": hive, "members": members}]),
        patch.object(registry, "live_members", return_value=list(members)),
    ):
        active, held = hive_agents.collect(store, hive, read, targets, int(time.time() * 1000))
        if len(active) != 2 or held:
            return False
        failed = True
        available, held = hive_agents.collect(store, hive, read, targets, int(time.time() * 1000))
    return retained(hive, active, available, held)


def retained(hive: str, original: list[hive_view.Agent], active: list[hive_view.Agent], held: set[str]) -> bool:
    if len(active) != 1 or held != {original[0].key} or active[0].key != original[1].key:
        return False
    commands: list[list[str]] = []
    panes = [
        {"pane_id": agent.key, "agent": agent.kind, "tokens": {"hive_agent": agent.key, "hive_route": agent.route}}
        for agent in original
    ]

    def cli(args: list[str]) -> dict[str, Any]:
        commands.append(args)
        return {"workspaces": [{"label": hive, "workspace_id": "workspace"}], "panes": panes}

    hive_view.Projection(hive, cli).sync(active, held)
    return (
        not any(command[:2] in (["pane", "close"], ["pane", "run"]) for command in commands)
        and any(
            command[:3] == ["pane", "report-agent", original[0].key] and "unknown" in command for command in commands
        )
        and any(
            command[:3] == ["pane", "report-agent", original[1].key] and "working" in command for command in commands
        )
    )


def silent_contract() -> bool:
    hive = names.fresh(set())
    target = f"ssh://worker@{hive}-0:2222"
    agent = hive_view.Agent("proof", "proof", f"{hive}-0", target, "terminal-0", "codex", "working")
    pane: dict[str, Any] = {"pane_id": "viewer"}
    typed: list[str] = []

    def herdr(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        args = command[command.index("--session") + 2 :]
        reply = ""
        if args[1] == "list":
            reply = json.dumps({"result": {"workspaces": [{"label": hive, "workspace_id": "w"}], "panes": [pane]}})
        elif args[1] == "run":
            typed.append(args[-1])
        elif {"--clear-state-labels", "--state-label"} <= set(args):
            return subprocess.CompletedProcess(command, 2, "", "cannot set and clear the same metadata field")
        elif args[1] == "report-metadata":
            pane["tokens"] = dict(args[at + 1].split("=", 1) for at, arg in enumerate(args) if arg == "--token")
        return subprocess.CompletedProcess(command, 0, reply, "")

    projection = hive_view.Projection(hive, hive_session.Runtime("proof", {}).cli)
    with patch.object(subprocess, "run", herdr):
        try:
            projection.sync([agent])
            projection.sync([agent])
        except (HiveError, ValueError):
            return False
    return len(typed) == 1 and pane.get("tokens", {}).get("hive_agent") == agent.key


def check() -> bool:
    return chart_contract() and projection_contract() and silent_contract()
