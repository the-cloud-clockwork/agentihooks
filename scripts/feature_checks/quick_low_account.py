"""Live check that a quick seat on a low account is told to hand off inside its own seat, asked of the installed quota
policy over a crew made up for it, with no pane, agent or session of this computer read or touched."""

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.quick import member, registry

SEAT, OWN_SEAT, NEW_TERMINAL = "eng-1", "agentihooks quick handoff", "agentihooks init-agent --handoff"


def told() -> bool:
    """Whether the quota notice names the quick handoff to a quick seat and a new terminal to any other session."""
    from hooks.context import quota_policy as policy

    target = policy.Candidate("other", 10.0, 0, time.time())
    decision = policy.Decision("handoff", "week", "probe", 99.0, None, target, (target,))
    with TemporaryDirectory() as home:

        def words(**seated: str) -> str:
            with patch.dict(os.environ, {"HOME": home, "AGENTIHOOKS_HOME": home, **seated}, clear=True):
                return policy.render(decision, "probe", home)

        folder = Path(home) / "crew"
        seat = registry.Seat(2, SEAT, "probe", "claude", "probe-writer")
        registry.save(folder, registry.Swarm("quick-probe", home, (seat,)))
        seated, alone = words(**{member.DIR_ENV: str(folder), member.SEAT_ENV: SEAT}), words()
    return OWN_SEAT in seated and NEW_TERMINAL not in seated and NEW_TERMINAL in alone and OWN_SEAT not in alone
