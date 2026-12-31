from typing import Any, cast
from unittest.mock import patch

from scripts.feature_checks import unread_notice_once
from scripts.hive import scope
from scripts.inbox import addresses, bus, record_bell
from scripts.inbox.relay import RELAYED
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof
from scripts.swarm.store import RedisStore


def pending_only() -> bool:
    lab = cast(Any, fresh_proof)
    redis: Any = lab._lab_client(lab._LabRecords())
    with (
        patch.object(scope, "member", return_value=""),
        patch.object(scope, "members", return_value=[]),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
        patch.object(addresses, "get_active_sessions", return_value={}),
        patch.object(redis, "scan_iter", return_value=()),
    ):
        names = cast(Any, RedisStore(redis).names)
        names.adopt("probe", "abcdef", "", "")
        sender, reader, other = (names.next("probe", "eng") for _ in range(3))
        inbox = InboxStore(redis, world="", keep_seat=True)
        history_of = cast(Any, inbox).history
        ended = inbox.send(sender, reader, "settled work")
        inbox.close(ended.id, reader, "done", "work completed")
        history = history_of(ended.id)
        redis.zadd(inbox.key("pending", reader), {ended.id: ended.created_at})
        redis.sadd(inbox.key("waiting"), reader)
        redis.sadd(inbox.key("indexed"), reader)
        real = inbox.send(sender, reader, "real unread work")
        if inbox.pending_items(reader) != [real] or inbox.pending() != [real]:
            return False
        if inbox.get(ended.id).state != "done" or history_of(ended.id) != history:
            return False
        source = InboxStore(redis, world="probe-member", keep_seat=True)
        with patch.object(scope, "member", return_value=source.world):
            original = source.send(sender, reader, "relayed work")
        received = inbox.send(sender, other, original.text, item_id=original.id)
        inbox.close(received.id, other, "done", "receiving work completed")
        received, history = inbox.get(received.id), history_of(received.id)
        if source.move_world(original.id, inbox, sender, "moved to the controller") != received:
            return False
        if history_of(received.id) != history or source.get(original.id).reason != RELAYED:
            return False
    return unread_notice_once.once()
