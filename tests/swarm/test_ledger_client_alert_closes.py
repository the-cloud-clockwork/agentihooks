"""The ledger client closes the alerts of many items in as few ledger writes as the operations limit allows."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import ledger_client

ITEMS = ["m-0", "m-1", "m-2"]
OUTCOME = "The message was closed."
Answer = Callable[[list[dict[str, Any]]], dict[str, Any]]


def answered(monkeypatch: pytest.MonkeyPatch, answer: Answer, limit: int) -> list[list[dict[str, Any]]]:
    """Every write sent, each answered by ``answer`` and holding at most ``limit`` operations."""
    writes: list[list[dict[str, Any]]] = []

    def call(slug: str, batch: list[dict[str, Any]]) -> dict[str, Any]:
        writes.append([{**op, "slug": slug} for op in batch])
        return answer(batch)

    monkeypatch.setattr(ledger_client, "OPS_LIMIT", limit)
    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call, Missing=ledger_client.LedgerGone))
    return writes


def accepted(batch: list[dict[str, Any]]) -> dict[str, Any]:
    return {"rejected": []}


def items(writes: list[list[dict[str, Any]]]) -> list[list[str]]:
    return [[op["item"] for op in write] for write in writes]


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_the_alerts_of_many_items_close_in_one_write_as_the_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    writes = answered(monkeypatch, accepted, 100)
    assert ledger_client.LedgerClient().close_items_alerts("demo", ITEMS, OUTCOME) == set()
    assert items(writes) == [ITEMS]
    assert {(op["slug"], op["op"], op["by"], op["outcome"]) for op in writes[0]} == {
        ("demo", "alert_close", "swarm", OUTCOME)
    }
    assert len({op["id"] for op in writes[0]}) == len(ITEMS)


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_no_item_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    writes = answered(monkeypatch, accepted, 100)
    assert ledger_client.LedgerClient().close_items_alerts("demo", [], OUTCOME) == set()
    assert writes == []


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_more_items_than_one_write_takes_go_out_in_the_fewest_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    writes = answered(monkeypatch, accepted, 2)
    assert ledger_client.LedgerClient().close_items_alerts("demo", ITEMS, OUTCOME) == set()
    assert items(writes) == [["m-0", "m-1"], ["m-2"]]


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_an_item_the_ledger_rejects_is_returned_and_the_others_are_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        return {"rejected": [op["id"] for op in batch if op["item"] == "m-1"]}

    writes = answered(monkeypatch, answer, 100)
    assert ledger_client.LedgerClient().close_items_alerts("demo", ITEMS, OUTCOME) == {"m-1"}
    assert items(writes) == [ITEMS]


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_write_refused_whole_returns_each_of_its_items_and_the_next_write_goes_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        if batch[0]["item"] == "m-0":
            raise SystemExit("server refused: 400 schema_invalid")
        return {"rejected": []}

    writes = answered(monkeypatch, answer, 2)
    assert ledger_client.LedgerClient().close_items_alerts("demo", ITEMS, OUTCOME) == {"m-0", "m-1"}
    assert items(writes) == [["m-0", "m-1"], ["m-2"]]


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_an_outage_ends_the_closes_at_the_write_that_met_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        raise SystemExit("ledger server not answering on http://ledger: refused")

    writes = answered(monkeypatch, answer, 1)
    with pytest.raises(ledger_client.LedgerUnreachable, match="not answering"):
        ledger_client.LedgerClient().close_items_alerts("demo", ITEMS, OUTCOME)
    assert items(writes) == [["m-0"]]
