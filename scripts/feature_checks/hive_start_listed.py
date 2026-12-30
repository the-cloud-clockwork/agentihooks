"""Live check that a start passes over a hive whose bus login does not list its swarm and goes to the next one, over hives
held in memory. It runs in a process of its own, so no service that loads the registered checks reaches the hive launch."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

SECONDS, NOW, SWARM = 60, 1_000_000, "probe"
REFUSAL = f"hive first does not claim starts of swarm {SWARM}"


def _taken(**listed: list[str]) -> str:
    """The hive that gets the start of a master, or the reason it waits, among hives in their order of preference, each
    with the swarms its bus login lists."""
    from scripts.hive import launch, registry, starts
    from scripts.swarm.capacity import Account
    from scripts.swarm.profile_choice import ProfileDecision
    from scripts.swarm.store import SwarmConfig
    from scripts.swarm_v2.runtime.base import SpawnRequest

    hives: dict[str, dict[str, Any]] = {
        name: {
            **registry._default(name, "yes"),  # pyright: ignore[reportPrivateUsage]
            "prefer": {"master": place},
            "repos": [SWARM],
            "heartbeat_at": NOW,
            "master_login": {"claude": "login"},
            "slots": [{"harness": "claude", "account": "account", "kind": "subscription", "cap": 2}],
            "agents": 0,
            "max_agents": 2,
            starts.FIELD: NOW,
            starts.SWARMS: swarms,
        }
        for place, (name, swarms) in enumerate(listed.items())
    }
    herdr = Mock(_quota_tasks={})
    herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    herdr._quota_accounts = [Account("claude", "account", "room", 0, 80, 80, 2)]

    def run_step(body: Callable[[Any], Any], _keys: object) -> Any:
        return body(store.redis)

    store = Mock()
    store.redis.get.return_value = None
    store.redis.hgetall.return_value = {}
    store.redis.now_ms.return_value = NOW
    store.redis.time.return_value = (NOW // 1000, NOW % 1000 * 1000)
    store.redis.zrangebyscore.return_value = []
    store.redis.zcard.return_value = 0
    store.redis.zscore.return_value = None
    store.redis.run_step.side_effect = run_step
    store.slugs.return_value = []
    store.agents.return_value = []
    launcher: Any = launch.HiveLaunch(store, SWARM, Mock(), herdr)
    request = SpawnRequest(
        SwarmConfig(SWARM, SWARM, 1, 1), "master", "master@probe-0001", {"id": "master", "seat": "master@probe"}
    )

    def show(_: object, name: str) -> dict[str, Any]:
        return hives[name]

    with (
        patch.object(launcher, "hives", return_value=list(hives.values())),
        patch.object(launcher, "user_bundle_refusal", return_value=""),
        patch.object(registry, "show", show),
        patch.object(launch.placement_waits, "observe"),
        patch.object(launch, "hosted_profiles", return_value={name: frozenset({"master"}) for name in hives}),
        patch.object(launch.lease, "now_ms", return_value=NOW),
        patch.object(
            launch.headroom, "read", return_value={"cpus": 16, "load5": 0, "total_mb": 16_384, "available_mb": 16_000}
        ),
    ):
        selected = launcher._admitted_selection(request)
    return selected.hive if isinstance(selected, launch.Selection) else selected.reason


def probe() -> bool:
    """Whether the preferred hive takes the start when its login lists the swarm, and is passed over for the next hive,
    or named with the swarm when there is none, when its login does not."""
    return [
        _taken(first=[SWARM], second=[SWARM]),
        _taken(first=["another"], second=["another", SWARM]),
        _taken(first=["another"]),
    ] == ["first", "second", REFUSAL]


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_start_listed"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
