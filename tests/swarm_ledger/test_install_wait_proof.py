from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import idle, install_wait, waits
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble
from tests.swarm.test_install_wait import TARGET, receipt
from tests.swarm_ledger.test_ledger_authority import (
    MASTER,
    SLUG,
    WORKER,
    admin_put,
    operation,
)
from tests.swarm_ledger.test_ledger_authority import (
    crew as crew,
)
from tests.swarm_ledger.test_ledger_authority import (
    live as live,
)


@pytest.mark.feature("install-ends-task-wait")
def test_install_receipt_passes_the_real_ledger_writer_and_preserves_existing_proof(
    crew: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    task_id = "t-install-receipt"
    status, state = admin_put(
        crew,
        operation(
            "task_add",
            by=MASTER,
            task=task_id,
            phase="p1",
            lane="eng",
            title="An hourly install records its measured result",
            description="word " * 40 + "\nProof: the stored install result passes.",
            not_duplicate="Only this task records the measured install result",
        ),
        operation(
            "task_update",
            by=MASTER,
            item=f"tasks/{task_id}",
            fields={"proof": {"output": "Earlier output", "feature": "slave-owned-reading"}},
        ),
    )
    assert status == 200
    assert isinstance(state, dict)
    assert not state.get("rejected")
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(slug=SLUG, repo="https://github.com/example/project", max_eng=1, max_ci=1))
    store.put_agent(SLUG, AgentRecord(name=WORKER, lane="eng", task=task_id))
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr(install_wait, "contains", lambda repo, commit, revision: True)
    at = 1798678799000
    waits.declare_wait(store.redis, SLUG, WORKER, at + 86400000, "", at, on=waits.on("install", TARGET, task_id))
    install_wait.publish(receipt(), [Path("/repo")])
    client = LedgerClient(service=True)
    task = client.task(SLUG, task_id)
    assert task is not None
    assert task["proof"]["feature"] == "slave-owned-reading"
    assert task["proof"]["output"].startswith("Earlier output\n\nHourly install completion\n")
    assert json.loads(task["proof"]["output"].split("Hourly install completion\n", 1)[1]) == receipt()
    assert task["state"] == "open" and not task["done"]
    assert (
        len(
            waits.end_pass(
                store, SLUG, {task_id: task}, InboxStore(store.redis), lambda _: None, at + 20000, lambda _: None
            )
        )
        == 1
    )
    assert idle.wait(store.redis, SLUG, WORKER) is None
