from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import merge_queue
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_branch_a_claim_continues_from_is_read_while_the_ledger_write_still_runs(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t1"]["branch"] = "engineer-old"
    asked = Event()
    during: list[bool] = []
    calls: list[dict[str, str]] = []
    write = rig.ledger.update_task

    def graphql(query: str, variables: dict[str, str], run: Any = None, timeout: float = 0) -> dict[str, Any]:
        calls.append(variables)
        asked.set()
        return {"repository": {"b0": {"target": {"oid": "abc123"}}}}

    def update_task(*args: Any, **fields: Any) -> Any:
        during.append(asked.wait(10))
        return write(*args, **fields)

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(rig.ledger, "update_task", update_task)

    admitted = rig.admitter.admit(SLUG, ask())

    assert during == [True]
    assert calls == [{"owner": "acme", "name": "app", "b0": "refs/heads/engineer-old"}]
    assert admitted["task"]["reclaim"]["remote_head"] == "abc123"


@pytest.mark.feature("claim-waits-side-by-side")
def test_a_branch_read_that_breaks_beside_a_claim_undoes_the_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t1"]["branch"] = "engineer-old"
    monkeypatch.setattr(merge_queue, "graphql", Mock(side_effect=RuntimeError("broken read")))

    with pytest.raises(RuntimeError, match="broken read"):
        rig.admitter.admit(SLUG, ask())

    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
