"""Live check that the failover drill's automation case gives a silent hive longer than its longest stall before it
counts as dead, played by the installed code on a made up clock. No container starts."""

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import automation_only_failover
from scripts.feature_checks.drill_log import drill
from scripts.packaging import automation_drill

LONGEST_STALL_SECONDS = 15
NETWORK = "net"


def outlasted() -> bool:
    """Whether the case waits longer than the longest stall between the workstation's loss and the proof."""
    now, lost, proved = [0.0], [0.0], [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def docker(*command: str, check: bool = True) -> SimpleNamespace:
        said = ""
        if command[0] == "run":
            said = "one" if "-d" in command else json.dumps({"ready": True})
            if command[-1] == "prove":
                proved[0], said = now[0], json.dumps(automation_only_failover.evidence())
        elif command[0] == "kill":
            lost[0] = now[0]
        elif command[0] == "inspect":
            host: dict[str, Any] = {
                "Id": "one",
                "Mounts": [],
                "State": {"Running": False},
                "NetworkSettings": {"Networks": {}},
            }
            said = json.dumps([host])
        elif command[0] == "ps":
            said = "nats\ncluster\n"
        return SimpleNamespace(returncode=0, stdout=said, stderr="")

    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
    with (
        TemporaryDirectory() as folder,
        patch.object(drill, "docker", docker),
        patch.object(drill, "time", clock),
        patch.object(automation_drill, "time", clock),
        redirect_stdout(io.StringIO()),
    ):
        automation_drill.run(NETWORK, "image", Path(folder))
    return proved[0] - lost[0] > LONGEST_STALL_SECONDS
