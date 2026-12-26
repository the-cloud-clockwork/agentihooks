"""A ledger write's receipts are kept the same in memory, by the double, and on NATS records, by the step."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

NOW = 1_000.5
ABOUT_RECEIPTS = """
test_hosted_receipts_survive_claim_loss_after_the_server_answers
test_hosted_receipts_keep_each_operation_and_remove_expired_entries
test_legacy_receipts_migrate_and_keep_the_original_acknowledgement
test_a_replayed_worker_update_returns_the_same_receipt
test_a_reused_operation_id_with_other_fields_is_an_operation_conflict
test_a_replayed_progress_after_newer_progress_is_answered_from_the_controller_receipts
"""


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("receipts") / "nats") as found:
        yield found


@pytest.fixture(params=["memory", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    from tests.store_double import StoreDouble

    if request.param == "memory":
        yield StoreDouble()
        return
    with opened(request.getfixturevalue("url"), f"receipts-{abs(hash(request.node.name))}") as records:
        yield records


def held(client: Any) -> dict[str, Any]:
    return {name: json.loads(raw) for name, raw in client.hgetall("receipts").items()}


@pytest.mark.feature("ledger-receipts-on-records")
def test_receipts_are_added_and_dropped_at_their_end(client: Any) -> None:
    from scripts.swarm_v2.hosted_ledger import RECEIPT_TTL, keep_receipts

    keep_receipts(client, "receipts", NOW)
    assert not client.exists("receipts")
    keep_receipts(client, "receipts", NOW, "past", json.dumps({"expires_at": NOW}))
    assert not client.exists("receipts")
    kept = {"expires_at": NOW + 0.25, "generation": 2, "digest": "ü"}
    keep_receipts(client, "receipts", NOW, "kept", json.dumps(kept))
    client.hset("receipts", "ended", json.dumps({"expires_at": 1}))
    keep_receipts(client, "receipts", NOW)
    assert held(client) == {"kept": kept}
    assert 0 < client.ttl("receipts") <= RECEIPT_TTL


@pytest.mark.feature("ledger-receipts-on-records")
def test_receipts_of_the_old_layout_are_carried_into_the_hash(client: Any) -> None:
    from scripts.swarm_v2.hosted_ledger import RECEIPT_TTL, keep_receipts

    client.set(
        "receipts", json.dumps({"generation": 7, "operations": {"one": {"digest": "a"}, "two": {"digest": "b"}}})
    )
    keep_receipts(client, "receipts", NOW, "three", json.dumps({"expires_at": NOW + 5}))
    carried = {"generation": 7, "expires_at": NOW + RECEIPT_TTL}
    assert held(client) == {
        "one": {"digest": "a", **carried},
        "two": {"digest": "b", **carried},
        "three": {"expires_at": NOW + 5},
    }


@pytest.mark.feature("ledger-receipts-on-records")
@pytest.mark.parametrize("name", ABOUT_RECEIPTS.split())
def test_the_hosted_ledger_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, f"tests/swarm_ledger/test_controller_hosted_ledger.py::{name}", tmp_path / "stored")
