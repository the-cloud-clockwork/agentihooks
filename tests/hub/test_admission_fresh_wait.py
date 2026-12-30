from types import SimpleNamespace
from typing import Any

import pytest

from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("swarm-spawn-claim-before-launch")
@pytest.mark.parametrize("waiting", ["", "fix", "verify"])
def test_a_fresh_wait_arriving_after_the_offer_check_prevents_admission(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, waiting: str
) -> None:
    rig.rows["t1"]["awaiting"] = waiting
    update = rig.ledger.update_task

    def arriving(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        rig.rows[task_id]["awaiting"] = "fresh"
        return update(slug, task_id, fields, **guards)

    monkeypatch.setattr(rig.ledger, "update_task", arriving)

    assert rig.admitter.admit(SLUG, ask()) is None
    assert rig.rows["t1"]["state"] == "open"
    assert rig.rows["t1"].get("claimed_by", "") == ""
    assert rig.rows["t1"]["awaiting"] == "fresh"
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.agents(SLUG) == []


@pytest.mark.feature("swarm-spawn-claim-before-launch")
@pytest.mark.parametrize("waiting", ["", "fix", "verify"])
def test_an_unchanged_repair_or_proof_wait_still_admits_its_seat(rig: SimpleNamespace, waiting: str) -> None:
    rig.rows["t1"]["awaiting"] = waiting

    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None
    assert rig.rows["t1"]["claimed_by"] == admitted["name"]
    assert rig.rows["t1"]["awaiting"] == waiting


@pytest.mark.feature("swarm-spawn-claim-before-launch")
def test_the_registered_claim_check_rejects_an_ignored_wait_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import claim_fresh_wait
    from scripts.hub.admission import Admission
    from scripts.swarm import fresh_proof

    assert "claim-fresh-wait" in fresh_proof.CHECKS
    check = claim_fresh_wait.refused
    assert check() is True
    mark = Admission._mark

    def without_wait(
        hub: Any, slug: str, request: dict[str, Any], row: dict[str, Any], name: str
    ) -> dict[str, Any] | None:
        update = hub.ledger.update_task

        def unguarded(_slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
            matched = {key: value for key, value in guards["if_match"].items() if key != "awaiting"}
            return update(_slug, task_id, fields, **{**guards, "if_match": matched})

        with monkeypatch.context() as patched:
            patched.setattr(hub.ledger, "update_task", unguarded)
            return mark(hub, slug, request, row, name)

    monkeypatch.setattr(Admission, "_mark", without_wait)
    assert check() is False
