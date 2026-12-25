"""Live check that a starting hive pod lifts only the drain of a stopping pod or of the sweep, over one hive record held
in memory. It runs in a process of its own, so no service that loads the registered checks reaches the hive command."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

SECONDS = 60
HIVE, REMOVING = "probe", "hive remove"


def _left(switch: str, *reasons: str) -> str:
    """The draining setting a start leaves on a hive that was drained for each of the reasons in turn."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import cli, hive_state, pod_identity, registry

    client = Mock()
    client.hgetall.return_value = {}
    with (
        patch.dict(os.environ, {pod_identity.SETTING: switch}),
        patch.object(hive_state, "records", return_value=open_bus(BusConfig()).state("hives")),
        patch.object(registry, "_index"),
        patch.object(cli, "redis_client", return_value=client),
    ):
        for reason in reasons:
            registry.update(client, HIVE, ["draining=yes"], drain=registry.Drain("probe", reason))
        if cli.main(["set", "--keep", "--started", HIVE, "ui=no"]):
            return ""
        return str((registry.show(client, HIVE) or {})["draining"])


def probe() -> bool:
    """Whether a start opens the hive after its own stop or the sweep, keeps it shut for hive remove, also when that came
    during a stop, and lifts nothing while the switch is off."""
    from scripts.hive import registry, sweep

    opened = [_left("true", reason) for reason in (registry.STOPPING, sweep.REASON)]
    kept = [_left("true", REMOVING), _left("true", registry.STOPPING, REMOVING), _left("false", registry.STOPPING)]
    return opened == ["no"] * 2 and kept == ["yes"] * 3


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_start_keeps_drain"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
