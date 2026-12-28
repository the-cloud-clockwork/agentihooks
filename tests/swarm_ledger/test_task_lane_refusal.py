import uuid
from typing import Any

import pytest

from scripts.swarm_ledger.api import schemas
from tests.swarm_ledger.test_api_v1 import authority_live as authority_live
from tests.swarm_ledger.test_api_v1 import live as live
from tests.swarm_ledger.test_api_v1 import request
from tests.swarm_ledger.test_ledger_authority import server


def post(live: dict[str, Any], operation: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    operation = {"id": uuid.uuid4().hex, "by": "swarm", **operation}
    target = schemas.target(operation)
    guards = {} if operation["op"] in schemas.UNGUARDED else {target: request(live, "GET", target)[1]["revision"]}
    return request(live, "POST", "operations", {"ops": [operation], "guards": guards})


def claimed_task(live: dict[str, Any]) -> dict[str, Any]:
    status, created = post(
        live,
        {
            "op": "task_add",
            "task": "t1",
            "title": "Owned repair",
            "description": "word " * 40 + "\nProof: the stored outcome passes.",
            "lane": "eng",
            "phase": "p1",
            "contract": {"must": "The number moved", "check": "Before and after", "judge": "Standards reader"},
        },
    )
    assert status == 200 and created["rejected"] == []
    status, claimed = post(
        live,
        {"op": "task_update", "item": "tasks/t1", "fields": {"state": "claimed", "claimed_by": "eng-owner"}},
    )
    assert status == 200 and claimed["rejected"] == []
    return request(live, "GET", "tasks/t1")[1]


@pytest.mark.feature("lane-change-refusal")
def test_a_claimed_lane_refusal_names_the_rule_and_holder(live: dict[str, Any]) -> None:
    before = claimed_task(live)
    operation = {
        "op": "task_update",
        "item": "tasks/t1",
        "fields": {"lane": "slave", "description": "Refused description " * 40},
    }
    for _ in range(2):
        status, answer = post(live, operation)
        assert status == 409
        assert answer["error"]["code"] == "operation_refused"
        message = answer["error"]["message"]
        assert "only a slave agent claims it" in message
        assert "eng-owner" in message
        assert request(live, "GET", "tasks/t1")[1] == before


@pytest.mark.feature("lane-change-refusal")
def test_releasing_a_claim_allows_the_slave_lane_change(live: dict[str, Any]) -> None:
    claimed_task(live)
    status, answer = post(
        live,
        {"op": "task_update", "item": "tasks/t1", "fields": {"lane": "slave", "state": "open", "claimed_by": ""}},
    )
    assert status == 200 and answer["rejected"] == []
    task = request(live, "GET", "tasks/t1")[1]["data"]
    assert (task["lane"], task["state"], task["claimed_by"]) == ("slave", "open", "")


@pytest.mark.feature("lane-change-refusal")
@pytest.mark.parametrize("error", [OSError("Backend failure"), ValueError("Invalid stored task")])
def test_a_task_update_store_failure_keeps_its_server_error(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    before = claimed_task(live)

    def failed(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(server.repository, "apply_ops", failed)
    assert post(live, {"op": "task_update", "item": "tasks/t1", "fields": {"description": "Not stored " * 40}}) == (
        500,
        {"error": {"code": "storage_error", "message": "Resource could not be read or written"}},
    )
    record = [found for found in caplog.records if found.name == "scripts.swarm_ledger.api.routes"][-1]
    assert record.levelname == "ERROR"
    assert record.getMessage() == "Ledger API storage failure"
    assert record.exc_info is not None and record.exc_info[1] is error
    assert request(live, "GET", "tasks/t1")[1] == before
