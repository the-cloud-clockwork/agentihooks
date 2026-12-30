"""Live check that the installed launch binds an agent already at work on its hive's answer, in every lane, still refuses
an answer that names another process, and drops a failed start only once its hive ended it. It runs in a process of its
own, so no service that loads the registered checks reaches the hive launch."""

import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SECONDS, SWARM, HIVE = 60, "probe", "probe-hive"
TARGET: dict[str, Any] = {"host_id": HIVE, "process_namespace": "namespace", "pid": 12, "pid_start": 34}


def _started(lane: str, state: str, target: dict[str, Any]) -> Any:
    from scripts.swarm import naming
    from scripts.swarm.store import AgentRecord

    return AgentRecord(
        naming.build("engineer", "a1b2c3", 1),
        lane,
        "probe",
        seat=f"probe@{SWARM}",
        state=state,
        hive=HIVE,
        harness="claude",
        account="login",
        route_kind="master-login",
        execution_id="probe",
        generation=1,
        runtime_target=target,
    )


def _bound(lane: str, state: str, target: dict[str, Any]) -> bool:
    """Whether the live answer of the hive is written to the started agent; False when its session is ended instead."""
    from scripts.hive import launch
    from scripts.hive.orders import Ack, Start
    from scripts.swarm.store import SwarmError

    agent = _started(lane, state, target)
    store = Mock()
    store.redis.hgetall.return_value = {}
    store.execution_registry.get.return_value = agent
    store.execution_occupants.return_value = {agent.seat: agent}
    launcher: Any = launch.HiveLaunch(store, SWARM, Mock(), Mock())
    order = Start(SWARM, "probe", 1, "", lane, "probe", "login", "claude", "master-login", "", 1, 0, HIVE)
    with (
        patch.object(launch.lease, "require_epoch"),
        patch.object(launch.admission, "release"),
        patch.object(launch.ledger_workspace, "launched_on"),
        patch.object(launcher, "reap_execution") as ended,
    ):
        try:
            done = launcher.complete(order, Ack("live", TARGET, execution={"pane_id": "pane"}))
        except SwarmError:
            return not ended.called
    written = store.execution_registry.update.call_args.args[1]
    return done.ok and (written.state, written.runtime_target) == ("working", TARGET)


def _kept(status: str) -> bool:
    """Whether a failed start its hive's last report still names is kept once the reap order was answered ``status``."""
    from scripts.hive.orders import Ack
    from scripts.swarm import seat_spawn
    from scripts.swarm.store import SwarmError

    agent = _started("slave", "working", {"host_id": HIVE})
    store = Mock()
    store.redis.hexists.return_value = True
    store.redis.hget.return_value = json.dumps(asdict(Ack(status, TARGET)))
    runtime = SimpleNamespace(live_names=lambda: {agent.name})
    return seat_spawn.may_live(store, SWARM, runtime, agent, SwarmError("no match"), False, 1)


def probe() -> bool:
    bare = {"host_id": HIVE}
    taken = [_bound(lane, state, bare) for lane in ("slave", "eng", "master") for state in ("suspect", "working")]
    other = _bound("slave", "working", {**TARGET, "pid": 99})
    return all(taken) and not other and (_kept("done"), _kept("failed")) == (False, True)


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.slave_start_ack"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
