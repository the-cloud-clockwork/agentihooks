"""Live check that hive remove and the terminal sync reach the terminals of both pods of a removed hive. It runs in a
process of its own, so no service that loads the registered checks reaches the administrator commands of hive remove."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

SECONDS = 60


def probe() -> bool:
    """Whether both reach the two terminals of a removed hive, and leave the one a hive carries as its own name."""
    from scripts.hive import auth, machine, registry, remove
    from scripts.swarm_v2.herdr import hive_lifecycle

    hive, pods = "hive-jr63", ["hive-jr63-0", "hive-jr63-1"]
    plan = remove.Plan("probe", hive, "", dry_run=True)

    def found(members: dict[str, dict[str, str]]) -> list[list[str]]:
        with (
            patch.object(auth, "members", return_value=members),
            patch.object(registry, "hives", return_value=[]),
            patch.object(machine, "targets", return_value={pod: pod for pod in pods}),
            patch.object(machine, "removed", return_value={hive: "hive removed"}),
        ):
            lines = remove.stop_services(Mock(), plan, remove.Host())
            retired = hive_lifecycle.retirements(Mock(), [], set(pods))
        return [[pod for pod in pods if any(line.endswith(pod) for line in lines)], sorted(retired.keys() & set(pods))]

    return found({}) == [pods] * 2 and found({"other": {"name": pods[1]}}) == [pods[:1]] * 2


def reached() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.hive_pod_terminals"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
