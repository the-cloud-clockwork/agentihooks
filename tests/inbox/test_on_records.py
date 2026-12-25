"""The inbox's own tests, run again with every key in NATS records instead of Redis."""

import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import hold, shares

ROOT = Path(__file__).resolve().parents[2]
OWN = {"test_on_records.py", "test_record_commands.py"}
NO_STORE = {
    "test_bus.py", "test_channel_bus.py", "test_channel_reconnect_alarm.py", "test_channel_server.py",
    "test_codex_error_variants.py", "test_hook_records.py", "test_inbox_backlog.py", "test_note_age.py",
    "test_record_client.py", "test_record_copies.py", "test_records_wait.py", "test_redis_acl.py",
    "test_seat_mail_stores_check.py", "test_store_calls.py", "test_swarm_without_redis_check.py",
}  # fmt: skip
ABOUT_REDIS_ALONE = {
    "test_live_processes.py",
    "test_mailbox_pages.py",
    "test_row_batches.py",
    "test_waker_reconnect.py",
}
WATCHES_REDIS_PY = """
test_dispatch.py::test_a_mailbox_read_watches_the_alias_and_the_owner_alias_list
test_dispatch.py::test_a_seen_mark_watches_the_alias_and_the_resolved_owner
test_dispatch.py::test_hook_delivery_watches_the_reservation_once_the_owner_expired
test_dispatch.py::test_own_and_release_watch_the_owner_and_open_deliveries
test_dispatch.py::test_renew_watches_the_owner
test_dispatch.py::test_reserve_and_commit_watch_the_seat_of_a_seat_item
test_dispatch.py::test_reserve_watches_every_key_it_reads
test_dispatch.py::test_submitting_watches_the_item
test_settlement.py::test_warmed_inbox_indexes_do_not_reload_closed_messages_for_a_settlement_reminder
test_store.py::test_open_index_rebuild_observes_concurrent_mail_changes
test_wake.py::test_many_pending_items_share_batched_wake_reads_without_changing_seen_or_fyi_behavior
"""
CUTS_REDIS_OFF = """
test_channel_reconnect.py::test_channel_opens_while_redis_is_down_and_delivers_after_restore
test_channel_reconnect.py::test_channel_reconnect_backoff_caps_at_thirty_seconds
test_channel_reconnect.py::test_running_channel_rechecks_pending_items_after_redis_returns
test_codex_pump.py::test_a_lost_notify_is_recovered_by_the_scan_and_not_before
"""
FILLS_OVER_ONE_STEP = """
test_addresses.py::test_an_unknown_address_check_issues_no_scan_and_the_same_redis_calls_at_any_keyspace_size
test_cli.py::test_a_listing_across_name_alias_and_seat_reads_no_pipeline_above_the_batch
test_index_rebuild_batches.py::test_open_index_rebuild_reads_a_large_mailbox_in_bounded_batches[2001]
test_index_rebuild_batches.py::test_pending_back_fill_reads_a_large_mailbox_in_bounded_batches[2001]
"""
COPIES_WITH_DUMP = "test_migration.py::test_snapshot_copies_all_open_states_and_worlds_without_rebuilding_indexes"
WAITS_FOR_A_SCRIPT = "test_exits.py::test_the_exit_sweep_settles_from_the_live_task_state_not_the_tick_snapshot"
LEFT_OUT = " ".join(
    [WATCHES_REDIS_PY, CUTS_REDIS_OFF, FILLS_OVER_ONE_STEP, COPIES_WITH_DUMP, WAITS_FOR_A_SCRIPT]
).split()
IN_SHARES = {
    "test_addresses.py": 2, "test_channel_poisoned_item.py": 3, "test_cli.py": 2, "test_codex_pump.py": 4,
    "test_codex_stand_down.py": 2, "test_confirmation.py": 3, "test_decided_events.py": 2, "test_dispatch.py": 5,
    "test_exits.py": 4, "test_member_mail.py": 5, "test_migration.py": 3, "test_operator_writes.py": 4,
    "test_pending_set.py": 4, "test_pool.py": 3, "test_reply_after_retirement.py": 4, "test_retired_note_vectors.py": 2,
    "test_store.py": 3, "test_task_notice_exits.py": 2, "test_terminal_mail.py": 5, "test_wake_outcomes.py": 2,
}  # fmt: skip
FILES = [
    share
    for path in sorted(Path(__file__).parent.glob("test_*.py"))
    if "nats" not in path.name and path.name not in OWN | NO_STORE | ABOUT_REDIS_ALONE
    for share in shares(f"tests/inbox/{path.name}", IN_SHARES.get(path.name, 1))
]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


@pytest.mark.feature("swarm-record-store")
@pytest.mark.timeout(180)
@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", [f"tests/inbox/{test}" for test in LEFT_OUT])


STORES = """
def test_planted():
    from tests.store_double import StoreDouble

    assert StoreDouble().set("a", 1)
"""
READS = """
def test_planted():
    from tests.store_double import StoreDouble

    assert StoreDouble().get("a") is None
"""


@pytest.mark.feature("swarm-record-store")
def test_a_listed_file_that_stores_a_record_fails_by_its_name(tmp_path: Path) -> None:
    planted = {"test_note_age.py": STORES, "test_store_calls.py": READS, "test_store.py": STORES}
    assert planted.keys() & NO_STORE == {"test_note_age.py", "test_store_calls.py"}
    for name, source in planted.items():
        (tmp_path / name).write_text(source)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist"]
    command += ["-p", "tests.inbox.conftest", str(tmp_path)]
    found = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    said = found.stdout + found.stderr
    assert "3 passed, 1 error" in said, said
    named = re.findall(r"^E +AssertionError: tests/inbox/(\S+) is listed in NO_STORE", said, re.MULTILINE)
    assert named == ["test_note_age.py"], said
