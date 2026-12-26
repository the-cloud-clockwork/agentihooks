"""Live check that the installed agentihooks duty-state keeps one state of the seat duties between two computers, played
over a store held in memory and two empty throwaway homes."""

import os
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

SLUG, ROUND = "probe", "round"


def shared() -> bool:
    """Whether the second computer reads what the first wrote, adds after it and claims the round only once the first
    released it, with no file left in either home."""
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.swarm import duty_state

    states = MemoryBus(BusConfig(backend="memory"), lambda: 0).state("duties")
    with (
        TemporaryDirectory() as root,
        patch.object(duty_state, "AtomicStateStore", Mock(return_value=states)),
        patch.object(duty_state.swarm_store, "connect", Mock()),
    ):

        def on(computer: str, action: str, what: str, given: str = "") -> tuple[int, str]:
            home, shown = Path(root, computer), StringIO()
            home.mkdir(exist_ok=True)
            with (
                patch.dict(os.environ, {"AGENTIHOOKS_AGENT_NAME": f"slave-{computer}"}),
                patch.object(Path, "home", Mock(return_value=home)),
                patch.object(duty_state, "socket", Mock(gethostname=Mock(return_value=computer))),
                patch.object(sys, "stdin", StringIO(given)),
                redirect_stdout(shown),
            ):
                return duty_state.main([action, SLUG, what]), shown.getvalue()

        def went_on(what: str) -> bool:
            on("one", "append", what, "first entry")
            seen = on("two", "read", what)[1]
            on("two", "append", what, "second entry")
            ends = [line.partition("UTC ")[2] for line in on("one", "read", what)[1].splitlines()]
            first, second = "slave-one on one: first entry", "slave-two on two: second entry"
            return first in seen and ends == [first, second]

        took = on("one", "claim", ROUND) == (0, "claimed\n")
        refused = on("two", "claim", ROUND) == (1, "refused\n")
        kept = all([went_on(what) for what in duty_state.GROWING])
        on("one", "release", ROUND)
        freed = on("two", "claim", ROUND) == (0, "claimed\n")
        unwritten = not any(any(home.iterdir()) for home in Path(root).iterdir())
    return took and refused and kept and freed and unwritten
