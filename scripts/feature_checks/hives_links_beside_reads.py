"""Live check that the hives answer of the swarm page asks for the links of the masters members before its first reads
end, asked of the installed answer with its other reads held back."""

import threading
from typing import Any
from unittest.mock import MagicMock, patch

WAIT_S = 5.0


def beside() -> bool:
    """Whether the links are asked for while the first reads of the answer still wait."""
    from scripts.hive import auth, launch
    from scripts.swarm_ledger.api import hives

    asked = threading.Event()

    def parts(_: object) -> dict[str, str]:
        asked.set()
        return {}

    def first_reads(*_: object) -> list[dict[str, Any]]:
        return [{"asked": asked.wait(WAIT_S)}]

    with patch.object(auth, "parts", parts), patch.object(launch, "in_few_rounds", first_reads):
        return hives.view(MagicMock(), 0) == [{"asked": True}]
