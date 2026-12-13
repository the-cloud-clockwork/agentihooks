from typing import Any

import pytest

from scripts.swarm_ledger.api import client as api_client
from scripts.swarm_ledger.api import schemas
from tests.swarm_ledger.test_api_v1 import SLUG, authority_live, live, request

MASTER = "master@a1b2c3-0001"

__all__ = ["authority_live", "live"]


def _members(live: dict) -> dict:
    return {row["id"]: row for row in request(live, "GET", "members")[1]["data"]}


def _join(name: str, operation_id: str = "") -> dict:
    payload: dict[str, Any] = {"ops": [{"op": "join", "id": f"join-{name}", "by": name}]}
    return {**payload, "operation_id": operation_id} if operation_id else payload


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_join_stays_unguarded() -> None:
    assert "join" in schemas.UNGUARDED
    assert schemas.target({"op": "join", "by": "a"}) == "members"


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_a_join_with_a_stale_members_guard_is_applied(live: dict) -> None:
    stale = request(live, "GET", "members")[1]["revision"]
    assert request(live, "POST", "operations", {**_join("first"), "guards": {"members": stale}})[0] == 200
    status, ack = request(live, "POST", "operations", {**_join("second"), "guards": {"members": stale}})
    assert (status, ack["applied"]) == (200, ["join-second"])
    assert {"first", "second"} <= set(_members(live))


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_a_join_needs_no_members_guard(live: dict) -> None:
    status, ack = request(live, "POST", "operations", {**_join("unguarded"), "guards": {}})
    assert (status, ack["applied"]) == (200, ["join-unguarded"])


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_fifteen_joins_land_when_members_change_between_guard_and_post(
    live: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.swarm_ledger.test_ledger_authority import core, ledger

    client = api_client.ResourceClient(ledger.BASE, ledger.credentials(SLUG, service=True))
    monkeypatch.setattr(api_client, "BACKOFF", 0)
    read = client.request
    raced: list[str] = []

    def racing(slug: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        reply = read(slug, path, payload)
        if path == "members" and payload is None:
            raced.append(f"rival-{len(raced)}")
            core.sync(SLUG, ops=[{"op": "join", "id": raced[-1], "by": raced[-1]}])
        return reply

    monkeypatch.setattr(client, "request", racing)
    names = [f"agent-{index}" for index in range(15)]
    for name in names:
        client.mutate(SLUG, [{"op": "join", "id": f"join-{name}", "by": name}])
    assert set(names) <= set(_members(live))


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_a_master_keeps_its_orchestrator_role_on_a_stale_guard_rejoin(live: dict) -> None:
    fresh = request(live, "GET", "members")[1]["revision"]
    first = {"ops": [{"op": "join", "id": "boss-join", "by": MASTER, "role": "orchestrator"}]}
    assert request(live, "POST", "operations", {**first, "guards": {"members": fresh}})[0] == 200
    stale = request(live, "GET", "members")[1]["revision"]
    assert request(live, "POST", "operations", {**_join("other"), "guards": {"members": stale}})[0] == 200
    assert request(live, "POST", "operations", {**_join(MASTER), "guards": {"members": stale}})[0] == 200
    assert _members(live)[MASTER]["role"] == "orchestrator"


@pytest.mark.feature("concurrent-joins-never-conflict")
def test_a_replayed_join_operation_applies_once(live: dict) -> None:
    stale = request(live, "GET", "members")[1]["revision"]
    assert request(live, "POST", "operations", {**_join("rival"), "guards": {"members": stale}})[0] == 200
    payload = {**_join("replayed", "replayed-join"), "guards": {"members": stale}}
    first = request(live, "POST", "operations", dict(payload))
    second = request(live, "POST", "operations", dict(payload))
    assert first[0] == second[0] == 200
    assert first[1]["applied"] == second[1]["applied"] == ["join-replayed"]
    events = request(live, "GET", "events")[1]["data"]
    assert [event["by"] for event in events if event.get("kind") == "joined"].count("replayed") == 1
