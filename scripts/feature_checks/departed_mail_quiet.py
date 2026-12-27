from typing import Any, cast
from unittest.mock import Mock, patch


def _case(successor: bool, informational: bool, departed: bool = True) -> bool:
    from scripts.hive import scope
    from scripts.inbox import addresses, bus, exits, record_bell, wake
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    with (
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(addresses, "get_active_sessions", return_value={}),
        patch.object(redis, "scan_iter", return_value=()),
    ):
        inbox, store = InboxStore(redis, world=""), RedisStore(redis)
        slug = "probe"
        store.names.adopt(slug, "abcdef", "", "")
        reader, sender, boss_name = (store.names.next(slug, lane) for lane in ("eng", "eng", MASTER))
        seat = f"{naming.seat_label('eng', 1)}@{slug}"
        inbox.seats.occupy(seat, reader, 1)
        agent = AgentRecord(reader, "eng", "work", harness="claude", seat=seat)
        boss = AgentRecord(boss_name, MASTER, MASTER, harness="claude")
        item = inbox.send(
            sender, reader, "finish the work" if not informational else "seen, thank you", fyi=informational
        )
        if departed:
            inbox.seats.record_exit(reader, seat if successor else "", "handed off")
        ledger, herdr = Mock(), Mock()
        wake.wake_pass(inbox, slug, [agent, boss], herdr, ledger, item.created_at + 300_000, 300_000)
        raised = inbox.inbox(boss_name)
        if not departed:
            return len(raised) == 1 and not ledger.raise_alert.called
        if raised or ledger.raise_alert.called or inbox.get(item.id).state != "pending":
            return False
        with patch.object(store, "agents", return_value=[boss]):
            for _ in range(2):
                exits.sweep(inbox, slug, store, lambda: {})
        if informational:
            return inbox.get(item.id).state in {"done", "cancelled"} and not inbox.inbox(sender)
        if successor:
            next_reader = store.names.next(slug, "eng")
            inbox.seats.occupy(seat, next_reader, item.created_at + 300_001)
            return [mail.id for mail in inbox.inbox(next_reader)] == [item.id] and not inbox.inbox(sender)
        return inbox.get(item.id).state == "cancelled" and len(inbox.inbox(sender)) == 1


def quiet() -> bool:
    return all(
        _case(successor, informational) for successor in (False, True) for informational in (False, True)
    ) and _case(False, False, departed=False)
