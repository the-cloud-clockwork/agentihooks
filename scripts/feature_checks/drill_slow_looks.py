"""Live check that the failover drill outlasts slow looks for the scheduler's holder, played by the installed code on a
made up clock. No container starts."""

import json
from types import SimpleNamespace
from unittest.mock import patch

SLOW = (16.5, 100.0, 5.0)
HOLDER = {"pid": 7}


def outlasted() -> bool:
    """Whether the drill still finds the holder on its third look, long past the time it waits for."""
    from scripts.packaging import failover_drill

    now, looks = [0.0], list(SLOW)

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def docker(*command: str, check: bool = True) -> SimpleNamespace:
        if "-d" in command:
            return SimpleNamespace(stdout="one")
        sleep(looks.pop(0))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"holder": None if looks else HOLDER}))

    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
    with patch.object(failover_drill, "docker", docker), patch.object(failover_drill, "time", clock):
        try:
            return failover_drill.Drill("net", "image", 0).holder() == ("one", HOLDER)
        except RuntimeError:
            return False
