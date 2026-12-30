"""Live check that a message which changes at every try of the installed exits sweep is left for the next one, while the
messages beside it are settled, asked over a made up store."""

from typing import Any, cast
from unittest.mock import patch

SWARM, CODE = "probe", "abcdef"


def _states() -> list[list[str]]:
    """The states of the messages of three agents that left, after a sweep in which the second message keeps moving and
    after the next sweep."""
    from scripts.hive import scope
    from scripts.inbox import bus, exits, record_bell
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.store import InboxStore
    from scripts.storage.errors import Changed
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import RedisStore

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    names = [naming.build("engineer", CODE, number) for number in (1, 2, 3)]
    write = cast(Any, InboxStore)._try_redirect

    def tasks() -> dict[str, dict[str, str]]:
        return {name: {"claimed_by": name, "state": "done"} for name in names}

    with (
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(redis, "scan_iter", return_value=()),
    ):
        inbox, store = InboxStore(redis, world=""), RedisStore(redis)
        cast(Any, store.names).adopt(SWARM, CODE, "", "")
        for number, name in enumerate(names, 1):
            store.seats.occupy(f"eng-{number}@{SWARM}", name, 1)
        items = [inbox.send(exits.BY, name, "probe").id for name in names]

        def moving(inbox: InboxStore, item_id: str, *args: Any) -> Any:
            if item_id == items[1]:
                raise Changed()
            return write(inbox, item_id, *args)

        def swept() -> list[str]:
            cast(Any, exits).sweep(inbox, SWARM, store, tasks)
            return [inbox.get(item).state for item in items]

        with patch.object(InboxStore, "_try_redirect", moving):
            first = swept()
        return [first, swept()]


def left_for_the_next() -> bool:
    from scripts.inbox.store import InboxError

    try:
        return _states() == [["cancelled", "pending", "cancelled"], ["cancelled"] * 3]
    except InboxError:
        return False
