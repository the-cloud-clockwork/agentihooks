import tempfile
from pathlib import Path
from typing import Any

from scripts.scheduler.pane_watch import Watch
from scripts.swarm import naming


class Herdr:
    def __init__(self) -> None:
        self.actions = 0
        self.notices = 0

    def machines(self) -> list[str]:
        return ["local"]

    def observe(self, machine: str) -> list[dict[str, Any]]:
        return [
            {
                "slug": "probe",
                "agent": naming.build("engineer", "a1b2c3", 1),
                "execution": "probe",
                "pane": "probe-pane",
                "terminal": "probe-terminal",
                "owned": True,
                "present": True,
                "agent_alive": True,
                "viewer_alive": False,
                "last_lines": "viewer ended",
            }
        ]

    def act(self, machine: str, row: dict[str, Any], action: str) -> None:
        if action != "reopen":
            raise RuntimeError("unexpected pane mutation")
        self.actions += 1

    def notify(self, slug: str, reason: str) -> None:
        self.notices += 1

    def current_targets(self, machine: str) -> dict[str, str] | None:
        return None

    def refresh(self, targets: dict[str, str]) -> None:
        raise RuntimeError("unexpected machine mutation")

    def slugs(self) -> list[str]:
        return ["probe"]


def probe() -> bool:
    backend = Herdr()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for now in (1000, 1120, 1240, 1360, 1480):
            Watch(root, backend).run_pass(now)
        evidence = Watch(root, backend).last_day(1480)
        return (
            backend.actions == 3
            and backend.notices == 1
            and any(row["action"] == "reopen" and row["outcome"] == "success" for row in evidence)
        )
