"""Live check that a master start on a hive takes only an account of the harness the master lane is set to, over one hive
held in memory. It runs in a process of its own, so no service that loads the registered checks reaches the hive launch."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

SECONDS, NOW, REPO = 60, 1_000_000, "probe"


def _chosen(agent: str, *harnesses: str) -> str:
    """The harness a front door master takes on a hive with a claude ai login and a slot of each of the harnesses, or the
    reason it waits, while the master lane is set to ``agent``."""
    from scripts.hive import launch, registry
    from scripts.swarm.capacity import Account
    from scripts.swarm.profile_choice import ProfileDecision
    from scripts.swarm.store import SwarmConfig

    slots = [{"harness": name, "account": name, "kind": "subscription", "cap": 2} for name in harnesses]
    hive: dict[str, Any] = {
        **registry._default("probe"),  # pyright: ignore[reportPrivateUsage]
        "ui": "yes",
        "excluded": [],
        "repos": [REPO],
        "heartbeat_at": NOW,
        "master_login": {"claude": "login"},
        "slots": slots,
        "agents": 0,
        "max_agents": 2,
    }
    herdr = Mock(_quota_tasks={})
    herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    herdr._quota_accounts = [Account(name, name, "room", 0, 80, 80, 2) for name in harnesses]
    config = SwarmConfig("probe", REPO, 1, 1, lanes={"master": {"agent": agent}} if agent else {})

    def run_step(body: Callable[[Any], Any], _keys: object) -> Any:
        return body(store.redis)

    store = Mock()
    store.redis.get.return_value = None
    store.redis.hgetall.return_value = {}
    store.redis.run_step.side_effect = run_step
    store.slugs.return_value = []
    launcher: Any = launch.HiveLaunch(store, config.slug, Mock(), herdr)
    with (
        patch.object(launcher, "hives", return_value=[hive]),
        patch.object(launch.placement_waits, "observe"),
        patch.object(launch, "hosted_profiles", return_value={"probe": frozenset({"master"})}),
        patch.object(launch.lease, "now_ms", return_value=NOW),
    ):
        selected = launcher.select(config, "master", {"id": "master", "seat": "master@probe"})
    return selected.account.harness if isinstance(selected, launch.Selection) else selected.reason


def probe() -> bool:
    """Whether a Codex lane takes the Codex account beside a claude ai login, waits and names the setting without one,
    and a lane with no setting still takes Claude."""
    both = ("claude", "codex")
    waited = _chosen("codex", "claude")
    return (_chosen("codex", *both), _chosen("", *both)) == ("codex", "claude") and "set to codex" in waited


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.master_lane_harness"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
