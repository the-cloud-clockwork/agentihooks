"""Live check that a schedule aimed at a quick swarm seat whose handoff waits is told again once its old session can
answer, told once, and handed to its successor, asked over a quick folder of its own with no herdr."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

TEXT = "probe check"


def holds() -> bool:
    """Whether a firing missed by a working pane wakes the handed off session once, and opens its successor."""
    from scripts.quick import launch, member, paths, registry, room, tick
    from scripts.scheduler.slots import QuickSlot, delivering

    seat = registry.Seat(2, "eng-1", "probe", "claude", "probe", state=registry.PENDING)
    herdr = Mock()
    herdr.bare.return_value, herdr.typed.return_value, herdr.screen.return_value = False, "", ""
    herdr.status.return_value = "working"
    with TemporaryDirectory() as home, patch.object(tick, "LiveHerdr", return_value=herdr):
        folder = Path(home)
        swarm = registry.Swarm("probe", home, (seat,))
        registry.save(folder, swarm)
        paths.create(folder, [seat.seat])
        state = Mock()
        state.get.return_value = None
        with delivering(lambda _: True):
            event = {"owner": "probe", "payload": TEXT, "fired_at": 1}
            QuickSlot(home, seat.seat).deliver(event, "probe", state)
        missed = herdr.prompt.call_count == 0
        herdr.status.return_value = "idle"
        rounds = [tick.round_for(folder, herdr, Mock(), 1.0, Mock())[0]["outcome"] for _ in range(2)]
        woken = herdr.prompt.call_args_list == [call(seat.pane_id, tick.ROOM.format(count=1))]
        found = member.Member(folder, swarm, seat)
        handed = TEXT in launch.opening(found)
        room.unread(folder, seat.seat)
        told = missed and woken and rounds == ["room", "occupied"]
        return told and handed and TEXT not in launch.opening(found)
