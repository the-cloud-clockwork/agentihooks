from types import SimpleNamespace

import pytest

from scripts.swarm import ledger_client


def test_group_tasks_sends_the_lead_and_its_members_as_the_swarm(monkeypatch):
    sent = []

    def call(slug, batch):
        sent.extend((slug, op) for op in batch)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    ledger_client.LedgerClient().group_tasks("demo", "t1", ("t2", "t3"))
    [(slug, op)] = sent
    assert slug == "demo"
    assert op["id"].startswith("task_group-")
    assert {k: v for k, v in op.items() if k != "id"} == {
        "op": "task_group",
        "by": "swarm",
        "item": "tasks/t1",
        "members": ["t2", "t3"],
    }


def test_ungroup_tasks_sends_the_lead_as_the_swarm(monkeypatch):
    sent = []

    def call(slug, batch):
        sent.extend((slug, op) for op in batch)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    ledger_client.LedgerClient().ungroup_tasks("demo", "t1")
    [(slug, op)] = sent
    assert slug == "demo"
    assert op["id"].startswith("task_ungroup-")
    assert {k: v for k, v in op.items() if k != "id"} == {"op": "task_ungroup", "by": "swarm", "item": "tasks/t1"}


def test_ungroup_tasks_sends_the_expected_members_as_its_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, object]] = []

    def call(slug: str, batch: list[dict[str, object]]) -> dict[str, list[str]]:
        sent.extend(batch)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    ledger_client.LedgerClient().ungroup_tasks("demo", "t1", if_match={"group_members": ["t2"]})
    [op] = sent
    assert op["if_match"] == {"group_members": ["t2"]}


@pytest.mark.parametrize(
    "guards",
    [
        {"if_match": {"t1": {"state": "open"}}},
        {"transfers": {"t2": {"owner": "engineer@one", "branch": "b", "proof": "p"}}},
        {"if_match": {"t1": {"state": "open"}}, "transfers": {"t2": {"owner": "engineer@one"}}},
    ],
)
def test_group_tasks_sends_only_the_fences_and_transfers_it_is_given(
    monkeypatch: pytest.MonkeyPatch, guards: dict[str, dict[str, object]]
) -> None:
    sent: list[dict[str, object]] = []

    def call(slug: str, batch: list[dict[str, object]]) -> dict[str, list[str]]:
        sent.extend(batch)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    ledger_client.LedgerClient().group_tasks("demo", "t1", ["t2"], **guards)
    [op] = sent
    assert {k: v for k, v in op.items() if k not in ("id", "op", "by", "item", "members")} == guards
