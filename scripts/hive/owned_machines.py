"""The machines with a member or a hive record, by name. A member's login may not read the member records, so it asks the
hub over its own slot subject."""

from typing import TYPE_CHECKING, cast

from scripts.hive import account_slots, machine, scope

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

OPERATION = "owned_machines"
OLDER = "the hub runs an older release and cannot name the machines"


class HubOlder(RuntimeError):
    """The hub does not know the question yet."""


def names(redis: "StoreClient") -> set[str]:
    hive = scope.member()
    if not hive:
        return machine.owned(redis)
    try:
        answer = account_slots.ask(hive, {"op": OPERATION, "hive": hive})
    except account_slots.Unavailable as exc:
        if str(exc) == f"unknown slot operation {OPERATION!r}":
            raise HubOlder(OLDER) from exc
        raise
    found = cast("list[object]", answer) if isinstance(answer, list) else []
    named = {name for name in found if isinstance(name, str) and name}
    if not named or len(named) != len(found):
        raise ValueError("the hub named no machines")
    return named
