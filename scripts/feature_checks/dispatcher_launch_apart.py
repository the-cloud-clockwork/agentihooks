"""Live check that the pass starts a new dispatcher in a process of its own and returns, tells a failed launch and tries
it again, and starts none while the seat is reserved, asked of the installed pass with a stand in process starter."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

SEAT = "dispatcher@probe"
FAILED = "dispatcher spawn failed: probe"


def _pass(held: bool) -> tuple[list[str], bool, bool]:
    """The lines of one pass, whether it left one launch to a process it did not wait for, and whether it placed the
    dispatcher or reserved the seat itself beside a reservation already ``held``."""
    from scripts.swarm import dispatch_seat, master_fallback, seat_launch, seat_spawn

    def key(*parts: str) -> str:
        return ":".join(parts)

    def members(name: str) -> set[str]:
        return {SEAT} if held and name == seat_launch.index(store, "probe") else set()

    store: Any = MagicMock()
    store.key.side_effect = key
    store.agents.return_value = []
    store.redis.smembers.side_effect = members
    store.redis.mget.return_value = ["reservation"]
    store.redis.lrange.return_value = [f'["{FAILED}"]']
    found = [{"id": "probe"}]
    with (
        TemporaryDirectory() as folder,
        patch.object(seat_launch, "SWARM_HOME", Path(folder)),
        patch.object(seat_launch, "subprocess") as process,
        patch.object(master_fallback, "launch_env", return_value={}),
        patch.object(dispatch_seat, "open_triggers", return_value=found),
        patch.object(dispatch_seat, "_launch_triggers", return_value=found),
        patch.object(seat_spawn, "placed_elsewhere", return_value=""),
        patch.object(seat_spawn, "no_slot", return_value=""),
        patch.object(seat_spawn, "host_hold", return_value=""),
        patch.object(seat_spawn, "place") as place,
    ):
        process.Popen.return_value.pid = 1
        lines = dispatch_seat.run("probe", MagicMock(), store, MagicMock(held=None), {}, 1)
    starts = [one.kwargs.get("start_new_session") for one in process.Popen.call_args_list]
    apart = starts == [True] and not process.Popen.return_value.mock_calls
    return lines, apart, place.called or (held and store.redis.set.called)


def apart() -> bool:
    """Whether a pass leaves the launch to its own process after a failed one, and only tells the lines of the last
    launch while the seat is reserved."""
    from scripts.swarm import seat_launch

    started = seat_launch.STARTED.format(lane="dispatch", pid=1, seat=SEAT)
    return _pass(held=False) == ([FAILED, started], True, False) and _pass(held=True) == ([FAILED], False, False)
