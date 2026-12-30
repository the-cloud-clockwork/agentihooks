from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

STARTED = "dispatcher launch started"
HOST_FULL = "holding the dispatcher spawn: host memory room 0"
HIVES_FULL = "no headless hive for dispatch has room"
NO_SLOT = "no session slot for the dispatcher"


def _pass(refusal: str = "", slot: bool = True, hives: bool = True) -> list[str]:
    from scripts.swarm import dispatch_seat, seat_launch, seat_spawn

    runtime = SimpleNamespace(
        has_capacity=Mock(return_value=slot),
        placement_refusal=Mock(return_value=refusal),
        hive_launch=object() if hives else None,
    )
    store = MagicMock()
    store.config.return_value.max_agents = 0
    store.agents.return_value = []
    store.redis.lrange.return_value = []
    store.redis.smembers.return_value = set()
    triggers = [{"id": "open-priority", "kind": "priority"}]
    with (
        patch.object(dispatch_seat, "open_triggers", return_value=triggers),
        patch.object(dispatch_seat, "_launch_triggers", return_value=triggers),
        patch.object(seat_launch, "reserved", return_value=set()),
        patch.object(seat_launch, "start", return_value=[STARTED]),
        patch.object(seat_spawn, "host_hold", return_value=HOST_FULL),
    ):
        return dispatch_seat.run("probe", SimpleNamespace(state="running"), store, runtime, {}, 1)


def holds() -> bool:
    return (
        _pass() == [STARTED]
        and _pass(HIVES_FULL) == [HIVES_FULL]
        and [line.startswith(NO_SLOT) for line in _pass(slot=False)] == [True]
        and _pass(hives=False) == [HOST_FULL]
    )
