from typing import Any


def default_room(preempt: Any, probe: Any, eligible: Any, pushed: Any) -> Any:
    # ruleid: hub-preemption-without-hive-room
    return preempt.Placement(probe, eligible, pushed)


def positional_room(preempt: Any, probe: Any, eligible: Any, pushed: Any, crowded: Any) -> Any:
    # ok: hub-preemption-without-hive-room
    return preempt.Placement(probe, eligible, pushed, crowded)


def named_room(preempt: Any, probe: Any, crowded: Any) -> Any:
    # ok: hub-preemption-without-hive-room
    return preempt.Placement(probe, crowded=crowded)
