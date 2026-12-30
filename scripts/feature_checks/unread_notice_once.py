"""Live check that a seat full of unread mail gives its master one notice, and an alert about unread mail gives none."""

from typing import Any, cast
from unittest.mock import Mock, patch

MESSAGES, PASSES, WINDOW_MS = 20, 3, 300_000


def _engineer_once() -> bool:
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


def _slave_once() -> bool:
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import scope
    from scripts.hub.inbox_wake import InboxWake
    from scripts.inbox import addresses, bus, record_bell, wake
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, naming
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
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
        inbox, store, slug = InboxStore(redis, world=""), RedisStore(redis), "probe"
        store.create(SwarmConfig(slug, "/probe", max_eng=1, max_ci=1))
        cast(Any, store.names).adopt(slug, "abcdef", "", "")
        seats = [f"{naming.seat_label(lane, 1)}@{slug}" for lane in ("master", "slave")]
        agents = [
            AgentRecord(store.names.next(slug, lane), lane, lane, seat=seat, state="working")
            for lane, seat in zip(("master", "slave"), seats, strict=True)
        ]
        for agent in agents:
            cast(Any, store).put_agent(slug, agent)
            inbox.seats.occupy(agent.seat, agent.name, 1)
        sender = store.names.next(slug, "eng")
        mail = [inbox.send(sender, seats[1], f"finish part {n}") for n in range(2)]
        ledger, herdr = Mock(), Mock()
        ledger.close_items_alerts.return_value = set()
        for number in range(1, PASSES + 1):
            clock = ladder._Clock(mail[-1].created_at + number * WINDOW_MS, WINDOW_MS, 0)
            for item in inbox.pending():
                ladder.wake_item(inbox, slug, agents, herdr, ledger, item, clock)
        if ledger.raise_alert.call_count != 1:
            return False
        call = ledger.raise_alert.call_args
        alert = {
            "id": "al-1-0",
            "source": ledger_alerts.INBOX,
            "text": call.args[2],
            "item": call.kwargs["item"],
            "state": "open",
            "target": "master",
            "rev": 1,
        }
        cast(Any, ledger_alerts).deliver(inbox, slug, [alert], 1, seats[0])
        if len([item for item in inbox.inbox(seats[0]) if item.sender == ledger_alerts.SENDER]) != 1:
            return False
        if any(item.sender == ledger_alerts.SENDER for item in inbox.inbox(seats[1])):
            return False
        inbox.settle(mail[0].id, agents[1].name, "done", "answered")
        hub = InboxWake(cast(Bus, open_bus(BusConfig())), store=store, ledger=ledger, herdr=herdr)
        hub.flush()
        renewed = ledger.raise_alert.call_args.args[2]
        if len(ledger.raise_alert.call_args_list) != 2 or mail[1].id not in renewed or mail[0].id in renewed:
            return False
        inbox.settle(mail[1].id, agents[1].name, "done", "answered")
        hub.flush()
        hub.flush()
        return ledger.close_items_alerts.call_count == 1


def once() -> bool:
    return _engineer_once() and _slave_once()
