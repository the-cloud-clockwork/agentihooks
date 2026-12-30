"""Live check that the pass starts a new dispatcher in a process of its own and returns, tells a failed launch and tries
it again, and starts none while the seat is reserved, asked of the installed pass with a stand in process starter."""

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

SEAT = "dispatcher@probe"
FAILED = "dispatcher spawn failed: probe"
Serve = Callable[[Any], list[str]]


def _pass(
    seat: str, failed: str, serve: Serve, held: bool = False, taken: bool = False
) -> tuple[list[str], bool, bool]:
    """The lines of one pass ``serve`` runs on the store it is given, whether it left one launch to a process it did
    not wait for, and whether it placed the agent or reserved ``seat`` itself beside a reservation already ``held``.
    Another pass wins the reservation where it is ``taken``."""
    from scripts.swarm import master_fallback, seat_launch, seat_spawn

    def key(*parts: str) -> str:
        return ":".join(parts)

    def members(name: str) -> set[str]:
        return {seat} if held and name == seat_launch.index(store, "probe") else set()

    def reserve(name: str, value: str, nx: bool = False, px: int = 0) -> bool | None:
        return None if nx and taken else True

    store: Any = MagicMock()
    store.config.return_value.max_agents = 0
    store.key.side_effect = key
    store.agents.return_value = []
    store.redis.smembers.side_effect = members
    store.redis.set.side_effect = reserve
    store.redis.mget.return_value = ["reservation"]
    store.redis.lrange.return_value = [f'["{failed}"]']
    with (
        TemporaryDirectory() as folder,
        patch.object(seat_launch, "SWARM_HOME", Path(folder)),
        patch.object(seat_launch, "subprocess") as process,
        patch.object(master_fallback, "launch_env", return_value={}),
        patch.object(seat_spawn, "placed_elsewhere", return_value=""),
        patch.object(seat_spawn, "no_slot", return_value=""),
        patch.object(seat_spawn, "host_hold", return_value=""),
        patch.object(seat_spawn, "place") as place,
        patch.object(seat_spawn, "place_seat") as place_seat,
    ):
        process.Popen.return_value.pid = 1
        lines = serve(store)
    detached = [one.kwargs.get("start_new_session") for one in process.Popen.call_args_list] == [True]
    apart = detached and [name for name, _, _ in process.mock_calls] == ["Popen"]
    placed = place.called or place_seat.called
    return lines, apart, placed or (held and store.redis.set.called)


def leaves_apart(lane: str, seat: str, failed: str, serve: Serve) -> bool:
    """Whether a pass of ``lane`` tells the ``failed`` launch and leaves the next one to its own process, and starts
    none while ``seat`` is reserved or once another pass reserved it first."""
    from scripts.swarm import seat_launch

    started = seat_launch.STARTED.format(lane=lane, pid=1, seat=seat)
    quiet = ([failed], False, False)
    return (
        _pass(seat, failed, serve) == ([failed, started], True, False)
        and _pass(seat, failed, serve, held=True) == quiet
        and _pass(seat, failed, serve, taken=True) == quiet
    )


def _serve(store: Any) -> list[str]:
    """The lines of one dispatcher pass with one open trigger."""
    from scripts.swarm import dispatch_seat

    found = [{"id": "probe"}]
    with (
        patch.object(dispatch_seat, "open_triggers", return_value=found),
        patch.object(dispatch_seat, "_launch_triggers", return_value=found),
    ):
        return dispatch_seat.run("probe", MagicMock(), store, MagicMock(held=None), {}, 1)


def apart() -> bool:
    """Whether a pass tells a failed dispatcher launch and leaves the next one to its own process, and starts none
    while the seat is reserved or once another pass reserved it first."""
    return leaves_apart("dispatch", SEAT, FAILED, _serve)
