"""Live check that a worker whose look up of the live masters fails goes on with the fresh answer another session of its
host got, asked of the installed quota check in a folder of its own with made up answers and a made up clock."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

LOGINS = ("first", "second", "third")
START_S = 1_000_000
SAFETY_LINE = 30.0


def quick() -> bool:
    """Whether a worker on a stored login that no live master uses stays through two failed look ups 174 seconds apart
    when a neighbour had an answer in between, is held when that answer is 121 seconds old or nobody had one, and is
    held at once by a neighbour's answer that names its account."""
    from hooks import config
    from hooks.context import quota_policy
    from scripts.routing import master_account, reservation
    from scripts.swarm.store import Unreachable

    policy = cast(Any, quota_policy)
    stored = tuple(master_account.MasterAccount("claude", login) for login in LOGINS)
    live = Mock()
    clock = Mock()

    def line(session: str, at: int, master: str = "") -> float | None:
        """The line of the worker on the second login, after a look up that names master or fails."""
        live.side_effect = None if master else Unreachable("probe")
        live.return_value = (master_account.MasterAccount("claude", master),)
        clock.time.return_value = START_S + at
        return policy._own_ceiling(policy._held(reservation.slot_gate("claude", {}), session), "second", False)

    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(master_account, "load_live", live),
        patch.object(master_account, "load_logins", return_value=stored),
        patch.object(quota_policy, "time", clock),
        patch.object(quota_policy, "log"),
    ):
        alone = [line("alone", 0), line("alone", 174)]
        shared = [line("worker", 1_000), line("neighbour", 1_150, "first"), line("worker", 1_174)]
        old = line("worker", 1_271)
        named = [line("neighbour", 2_000, "second"), line("other", 2_001)]
    return (
        alone == [None, SAFETY_LINE]
        and shared == [None, None, None]
        and old == SAFETY_LINE
        and named == [SAFETY_LINE, SAFETY_LINE]
    )
