"""Live check that the sender of a message whose agent ended is told once when the message server goes silent between the
withdrawal and the notice, asked of the installed exits over a made up store."""

from contextlib import suppress
from typing import Any, cast
from unittest.mock import patch

SWARM, CODE, GONE, SENDER = "probe", "abcdef", "engineer@abcdef-0001", "probe-sender"


def _told(answer_lost: bool) -> list[int]:
    """How many notices the sender holds after a silent store ended the exit, and after each of two sweeps. With
    answer_lost the store took the notice before it went silent."""
    from scripts.hive import scope
    from scripts.inbox import bus, exits, record_bell
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.store import InboxStore
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import RedisStore

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    send = InboxStore.send

    def silent(inbox: InboxStore, *args: Any, **kwargs: Any) -> None:
        if answer_lost:
            send(inbox, *args, **kwargs)
        raise StoreSilent("no answer")

    with (
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(redis, "scan_iter", return_value=()),
    ):
        inbox, store = InboxStore(redis, world=""), RedisStore(redis)
        cast(Any, store.names).adopt(SWARM, CODE, "", "")
        item = inbox.send(SENDER, GONE, "probe")

        def held() -> int:
            return sum(item.id in notice.text for notice in inbox.inbox(SENDER))

        with patch.object(InboxStore, "send", silent), suppress(StoreSilent):
            exits.settle(inbox, GONE, "", "exited")
        found = [held()]
        for _ in range(2):
            cast(Any, exits).sweep(inbox, SWARM, store, dict[str, Any])
            found.append(held())
    return found


def told_once() -> bool:
    return _told(answer_lost=False) == [0, 1, 1] and _told(answer_lost=True) == [1, 1, 1]
