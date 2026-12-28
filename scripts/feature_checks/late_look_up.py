"""Live check that one failed look up of the live masters orders no running worker off its account, asked of the installed
quota check in a folder of its own with a made up answer and clock."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

LOGINS = ("first", "second", "third")
SILENT_S = 120
SECOND_S = 200
START_S = 1_000_000
SAFETY_LINE = 30.0


def quick() -> bool:
    """Whether a worker on a stored login that no live master uses stays through one failed look up, is held once two
    minutes brought no answer, gets two new minutes after an answer in between, and is held at once by an answer that
    names its account and by a failure after it, while the gate a launch asks holds every stored login on a failed look
    up."""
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
        silent = [line("quiet", 0, "first"), *(line("quiet", 1 + after) for after in (0, SILENT_S - 1, SILENT_S))]
        early = [line("again", 0, "first"), line("again", 1), line("again", 2, "first")]
        again = [*early, *(line("again", SECOND_S + after) for after in (0, SILENT_S - 1, SILENT_S))]
        after = 2 * SECOND_S
        named = [line("named", after, "first"), line("named", after + 1, "second"), line("named", after + 2)]
        launch = reservation.slot_gate("claude", {}).accounts
    return (
        silent == [None, None, None, SAFETY_LINE]
        and again == [None, None, None, None, None, SAFETY_LINE]
        and named == [None, SAFETY_LINE, SAFETY_LINE]
        and launch == frozenset(LOGINS)
    )
