"""The inbox's own tests, run again with every key in NATS records instead of Redis."""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import STORED_ENV, URL_ENV

ROOT = Path(__file__).resolve().parents[2]
OWN = {"test_on_records.py", "test_record_commands.py"}
NO_STORE = {
    "test_bus.py", "test_channel_bus.py", "test_channel_reconnect_alarm.py", "test_channel_server.py",
    "test_codex_error_variants.py", "test_note_age.py",
}  # fmt: skip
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
test_waker_reconnect.py::test_running_waker_wakes_pending_items_after_redis_returns
test_waker_reconnect.py::test_waker_reconnect_backoff_caps_and_rechecks_without_a_notification
"""
FILLS_OVER_ONE_STEP = """
test_addresses.py::test_an_unknown_address_check_issues_no_scan_and_the_same_redis_calls_at_any_keyspace_size
test_cli.py::test_a_listing_across_name_alias_and_seat_reads_no_pipeline_above_the_batch
test_index_rebuild_batches.py::test_open_index_rebuild_reads_a_large_mailbox_in_bounded_batches[2001]
test_index_rebuild_batches.py::test_pending_back_fill_reads_a_large_mailbox_in_bounded_batches[2001]
test_mailbox_pages.py::test_seat_mailbox_listing_bounds_index_reads
test_row_batches.py::test_a_large_history_lists_whole_when_a_new_connection_resets_large_first_pipelines
test_row_batches.py::test_a_listing_reads_again_after_the_server_closes_the_connection
test_row_batches.py::test_a_second_close_on_the_same_batch_is_raised
test_row_batches.py::test_rows_are_read_in_pipelines_of_five_hundred_in_order
test_row_batches.py::test_the_open_index_rebuilds_whole_when_a_new_connection_resets_large_first_pipelines
"""
COPIES_WITH_DUMP = "test_migration.py::test_snapshot_copies_all_open_states_and_worlds_without_rebuilding_indexes"
WAITS_FOR_A_SCRIPT = "test_exits.py::test_the_exit_sweep_settles_from_the_live_task_state_not_the_tick_snapshot"
LEFT_OUT = " ".join(
    [WATCHES_REDIS_PY, CUTS_REDIS_OFF, FILLS_OVER_ONE_STEP, COPIES_WITH_DUMP, WAITS_FOR_A_SCRIPT]
).split()
FILES = sorted(
    f"tests/inbox/{path.name}"
    for path in Path(__file__).parent.glob("test_*.py")
    if "nats" not in path.name and path.name not in OWN | NO_STORE
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("records") / "nats") as found:
        yield found


@pytest.mark.xdist_group("nats-inbox")
@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("name", FILES)
def test_the_inbox_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    stored = tmp_path / "stored"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += ["-p", "tests.inbox.records_backend", name]
    command += [f"--deselect=tests/inbox/{test}" for test in LEFT_OUT]
    environ = {**os.environ, URL_ENV: url, STORED_ENV: str(stored)}
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0
    assert sum(int(line) for line in stored.read_text().split()) > 0
