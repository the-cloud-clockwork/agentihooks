"""The inbox test files that store nothing, which test_on_records.py leaves out, and the count that holds them to it."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from scripts.inbox.records import Message
    from tests.store_double_client import MemoryRecords

NO_STORE = {
    "test_timer_dispatch.py",
    "test_bus.py", "test_channel_bus.py", "test_channel_reconnect_alarm.py", "test_channel_server.py",
    "test_codex_error_variants.py", "test_codex_idle_look_check.py", "test_hash_pages.py",
    "test_hook_hold_failure.py", "test_hook_records.py", "test_inbox_backlog.py",
    "test_inbox_idle_look.py", "test_inbox_push_loop.py", "test_listing_diagnostic_routing.py",
    "test_note_age.py", "test_record_client.py", "test_record_copies.py", "test_records_wait.py", "test_seat_mail_stores_check.py",
    "test_store_calls.py", "test_swarm_without_redis_check.py", "test_unnamed_session_address.py",
}  # fmt: skip


@contextmanager
def stores_nothing(file: str) -> Iterator[None]:
    """Fail, naming the test file, once a store double kept a record in the block. The gate every store opens with is
    none."""
    from scripts.inbox.records import GATE, LAST_OF
    from tests.store_double_client import MemoryRecords

    kept: list[str] = []
    publish = MemoryRecords._publish

    async def counted(records: "MemoryRecords", messages: "list[Message]", name: str) -> None:
        await publish(records, messages, name)
        written = [subject for subject, _, headers in messages if LAST_OF not in headers]
        kept.extend(subject for subject in written if subject != records._prefix + GATE)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(MemoryRecords, "_publish", counted)
        yield
    assert not kept, (
        f"tests/inbox/{file} is listed in NO_STORE and stored something, {len(kept)} in all; take it off the list, so "
        "that it runs on NATS records too"
    )
