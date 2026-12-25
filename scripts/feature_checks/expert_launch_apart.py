"""Live check that the pass starts an expert in a process of its own and returns, tells a failed launch and tries it
again, and starts none while the seat is reserved, asked of the installed pass with a stand in process starter."""

from typing import Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import dispatcher_launch_apart

SEAT = "expert-1@probe"
FAILED = "expert spawn failed on lineage expert-1: probe"


def _serve(store: Any) -> list[str]:
    """The lines of one expert seats pass over one running lineage with an empty seat."""
    from scripts.swarm import expert_lineage, expert_seat

    with (
        patch.object(expert_lineage, "closing", return_value=[]),
        patch.object(expert_lineage, "running", return_value=[MagicMock(id="expert-1", seat=SEAT)]),
        patch.object(expert_seat, "_left", return_value=[]),
    ):
        return expert_seat.run("probe", MagicMock(), store, MagicMock(held=None), 1)


def apart() -> bool:
    """Whether a pass tells a failed expert launch and leaves the next one to its own process, and starts none while
    the seat is reserved or once another pass reserved it first."""
    return dispatcher_launch_apart.leaves_apart("expert", SEAT, FAILED, _serve)
