import json
import os
import shlex
import subprocess
import time
from subprocess import run
from typing import Any
from urllib.parse import urlsplit

from scripts.hive import machine, names, registry
from scripts.swarm.lab_start_check import CannotTell
from scripts.swarm.store import AgentRecord, connect
from scripts.swarm_v2.herdr import hive_agents, hive_session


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
    workers = record.get("members", {})
    host = urlsplit(target).hostname
    if any(urlsplit(row.get("terminal_target", "")).hostname == host for row in workers.values()):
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
    return result


def check() -> bool:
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
