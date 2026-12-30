from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm import claim_hold, live_proof, readiness, ready
from scripts.swarm_ledger.ledger_tasks import _update_fields
from tests.helpers.seat import seat
from tests.swarm.profile_fixture import validated
from tests.swarm.test_cli import _handoff_doc, run, started
from tests.swarm.test_cli import env as base_env

_fixture = base_env, seat, validated


@pytest.fixture
def env(base_env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    _, ledger, _ = base_env
    update = ledger.update_task

    def merged(slug: str, task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return update(slug, task_id, _update_fields(ledger.rows[task_id], fields), **kwargs)

    monkeypatch.setattr(ledger, "update_task", merged)
    return base_env


@pytest.mark.feature("declared-live-proof-handoff")
@pytest.mark.parametrize("awaiting", ["fix", "fresh"])
def test_ordinary_handoff_preserves_the_existing_proof_state(
    env: Any, seat: Any, tmp_path: Path, awaiting: str
) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"]["awaiting"] = awaiting
    doc = _handoff_doc(tmp_path)

    assert run("sw", "--as", agent.name, "handoff", str(doc)) == 0

    assert ledger.rows["t1"]["awaiting"] == awaiting
    assert not ledger.rows["t1"].get("done")
    assert store.handoff("sw", "t1") == doc.read_text()
    assert store.handoff_envelope("sw", "t1")["claims"] == ["t1"]


@pytest.mark.feature("declared-live-proof-handoff")
@pytest.mark.parametrize("awaiting", ["", "fix"])
def test_declared_live_proof_goes_to_its_closing_seat_but_failed_repairs_go_to_builders(
    env: Any, seat: Any, tmp_path: Path, awaiting: str
) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"].update(
        awaiting=awaiting,
        proof={"fix": "https://github.com/o/r/commit/" + "a" * 40},
        contract={"must": "Live observation", "proof_seat": "slave-2@sw"},
    )
    doc = _handoff_doc(tmp_path)

    assert run("sw", "--as", agent.name, "handoff", str(doc), "--proof-seat", "slave-2@sw") == 0

    row = ledger.rows["t1"]
    assert row["state"] == "open" and not row["claimed_by"]
    assert not row.get("done")
    assert not store.claimant("sw", "t1")
    assert store.handoff("sw", "t1") == doc.read_text()
    assert row["contract"]["must"] == "Live observation"
    items = [item for item in InboxStore(store.redis).inbox("slave-2@sw") if item.task == "t1"]
    if awaiting == "fix":
        assert row["awaiting"] == "fix"
        assert not items
        assert readiness.ready(row, ledger.rows, ledger.state("sw"), {}, "", slug="sw")
    else:
        assert row["awaiting"] == live_proof.AWAITING
        assert row["contract"]["proof_seat"] == "slave-2@sw"
        assert len(items) == 1 and not items[0].fyi
        assert "t1" in items[0].text and "Live observation" in items[0].text
        assert claim_hold.hold(row, ledger.rows, ledger.state("sw"), {}, "", "sw")
        assert not readiness.ready(row, ledger.rows, ledger.state("sw"), {}, "", slug="sw")
        assert store.handoff_envelope("sw", "t1")["live_proof"] == {"awaiting": "live", "seat": "slave-2@sw"}


@pytest.mark.feature("declared-live-proof-handoff")
def test_a_later_handoff_keeps_the_live_declaration_and_its_single_message(env: Any, seat: Any, tmp_path: Path) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"].update(
        awaiting="live",
        proof={"fix": "https://github.com/o/r/commit/" + "a" * 40},
        contract={"proof_seat": "slave-2@sw"},
    )
    doc = _handoff_doc(tmp_path)

    assert run("sw", "--as", agent.name, "handoff", str(doc)) == 0

    row = ledger.rows["t1"]
    assert row["state"] == "open" and not row["claimed_by"]
    assert row["awaiting"] == "live" and not row.get("done")
    assert not readiness.ready(row, ledger.rows, ledger.state("sw"), {}, "", slug="sw")
    assert store.handoff_envelope("sw", "t1")["live_proof"]["seat"] == "slave-2@sw"
    assert run("sw", "--as", agent.name, "handoff", str(doc)) == 0
    assert ledger.rows["t1"]["awaiting"] == "live"
    assert len([item for item in InboxStore(store.redis).inbox("slave-2@sw") if item.task == "t1"]) == 1


@pytest.mark.feature("declared-live-proof-handoff")
def test_the_merge_pass_does_not_close_a_manual_live_proof(env: Any) -> None:
    store, ledger, _ = env
    row = ledger.rows["t1"]
    row.update(
        state="pr",
        awaiting="live",
        pr_url="https://github.com/o/r/pull/7",
        contract={"proof_seat": "slave-2@sw", "proof_landing": "https://github.com/o/r/pull/7"},
    )

    def unexpected(*args: object) -> None:
        pytest.fail("A manual live proof must stay with its closing seat")

    check = ready.Pass(store, "sw", ledger, unexpected, unexpected, 1)
    assert ready.merge_pass(check, {"t1": row}) == []
    assert row["awaiting"] == "live" and not row.get("done")


@pytest.mark.feature("declared-live-proof-handoff")
def test_a_merged_first_step_with_old_commit_proof_keeps_declared_live_steps_open(env: Any) -> None:
    store, ledger, _ = env
    row = ledger.rows["t1"]
    old_proof = {"evidence": "https://github.com/o/r/commit/" + "a" * 40}
    contract = {
        "must": "Both hives complete all four live steps",
        "check": "Observe every live step before closure",
        "judge": "Closing seat",
        "proof_seat": "slave-2@sw",
        "proof_landing": "https://github.com/o/r/pull/7",
    }
    row.update(
        state="pr",
        awaiting="live",
        pr_url="https://github.com/o/r/pull/7",
        description="Step one is merged; the remaining three live steps are still open",
        proof=old_proof.copy(),
        contract=contract.copy(),
    )

    def merged(*args: object) -> Any:
        return SimpleNamespace(state="MERGED")

    check = ready.Pass(store, "sw", ledger, merged, merged, 1)
    assert ready.merge_pass(check, {"t1": row}) == []
    assert row["state"] == "pr" and row["awaiting"] == "live" and not row.get("done")
    assert row["proof"] == old_proof and row["contract"] == contract
    messages = [item for item in InboxStore(store.redis).inbox("slave-2@sw") if item.task == "t1"]
    assert len(messages) == 1


@pytest.mark.feature("declared-live-proof-handoff")
def test_a_repair_arriving_at_the_declaration_write_is_not_hidden(
    env: Any, seat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"]["proof"] = {"fix": "https://github.com/o/r/commit/" + "a" * 40}
    update = ledger.update_task

    def repair(slug: str, task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        ledger.rows[task_id]["awaiting"] = "fix"
        return update(slug, task_id, fields, **kwargs)

    monkeypatch.setattr(ledger, "update_task", repair)

    assert run("sw", "--as", agent.name, "handoff", str(_handoff_doc(tmp_path)), "--proof-seat", "slave-2@sw") == 1
    assert ledger.rows["t1"]["awaiting"] == "fix"
    assert ledger.rows["t1"]["claimed_by"] == agent.name
    assert not store.handoff("sw", "t1")
    assert not InboxStore(store.redis).inbox("slave-2@sw")


@pytest.mark.feature("declared-live-proof-handoff")
def test_a_failed_seat_delivery_is_recovered_once_by_the_merge_pass(
    env: Any, seat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"]["proof"] = {"fix": "https://github.com/o/r/commit/" + "a" * 40}
    send = InboxStore.send

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise InboxError("Temporary inbox outage")

    with monkeypatch.context() as patch:
        patch.setattr(InboxStore, "send", unavailable)
        assert run("sw", "--as", agent.name, "handoff", str(_handoff_doc(tmp_path)), "--proof-seat", "slave-2@sw") == 1

    assert ledger.rows["t1"]["awaiting"] == "live"
    assert store.handoff("sw", "t1")
    assert InboxStore.send == send

    def no_remote(*args: Any) -> Any:
        pytest.fail("A retained live declaration needs no new landing lookup")

    check = ready.Pass(store, "sw", ledger, no_remote, no_remote, 1)
    ready.merge_pass(check, {"t1": ledger.rows["t1"]})
    ready.merge_pass(check, {"t1": ledger.rows["t1"]})
    assert len([item for item in InboxStore(store.redis).inbox("slave-2@sw") if item.task == "t1"]) == 1
    assert not ledger.rows["t1"].get("done")


@pytest.mark.feature("declared-live-proof-handoff")
def test_a_concurrent_proof_contract_change_is_preserved(
    env: Any, seat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"].update(
        proof={"fix": "https://github.com/o/r/commit/" + "a" * 40},
        contract={"must": "Old observation"},
    )
    update = ledger.update_task

    def revised(slug: str, task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        ledger.rows[task_id]["contract"] = {"must": "New required observation", "judge": "Independent judge"}
        return update(slug, task_id, fields, **kwargs)

    monkeypatch.setattr(ledger, "update_task", revised)

    assert run("sw", "--as", agent.name, "handoff", str(_handoff_doc(tmp_path)), "--proof-seat", "slave-2@sw") == 0
    assert ledger.rows["t1"]["contract"]["must"] == "New required observation"
    assert ledger.rows["t1"]["contract"]["judge"] == "Independent judge"
