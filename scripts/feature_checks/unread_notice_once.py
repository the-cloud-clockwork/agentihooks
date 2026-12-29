"""Live check that a seat full of unread mail gives its master one notice, and an alert about unread mail gives none."""

from typing import Any, cast
from unittest.mock import Mock, patch

MESSAGES, PASSES, WINDOW_MS = 20, 3, 300_000


def once() -> bool:
    """Whether twenty unread messages and one unread alert, taken one item at a time as the hub does, leave the master
    one notice with their number and the oldest, and the ledger one alert for each message and none for the alert."""
    from scripts.hive import scope
    from scripts.inbox import addresses, bus, record_bell, wake
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import MASTER, AgentRecord, RedisStore
    from scripts.swarm_ledger import ledger_alerts

    lab, ladder = cast(Any, fresh_proof), cast(Any, wake)
    redis: Any = lab._lab_client(lab._LabRecords())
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
        cast(Any, store.names).adopt(slug, "abcdef", "", "")
        reader, sender, boss_name = (store.names.next(slug, lane) for lane in ("eng", "eng", MASTER))
        seat = f"{naming.seat_label('eng', 1)}@{slug}"
        inbox.seats.occupy(seat, reader, 1)
        agent = AgentRecord(reader, "eng", "work", harness="claude", seat=seat)
        boss = AgentRecord(boss_name, MASTER, MASTER, harness="claude")
        mail = [inbox.send(sender, seat, f"finish part {n}") for n in range(MESSAGES)]
        raised = {"id": "al-1-0", "source": ledger_alerts.INBOX, "text": ladder._operator_text(mail[0])}
        alert = inbox.send(ledger_alerts.SENDER, seat, cast(Any, ledger_alerts).message(slug, raised))
        ledger, herdr = Mock(), Mock()
        for number in range(1, PASSES + 1):
            clock = ladder._Clock(alert.created_at + number * WINDOW_MS, WINDOW_MS, 0)
            for item in inbox.pending():
                ladder.wake_item(inbox, slug, [agent, boss], herdr, ledger, item, clock)
        notices = inbox.inbox(boss_name)
        alerted = sorted(call.kwargs["item"] for call in ledger.raise_alert.call_args_list)
        return (
            len(notices) == 1
            and f"{MESSAGES} messages to {seat}" in notices[0].text
            and mail[0].id in notices[0].text
            and alerted == sorted(item.id for item in mail)
        )
