from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import admission as hive_admission
from scripts.swarm.ledger_client import LedgerRefused
from tests.hub import test_admission
from tests.hub.test_admission import SLUG, ask

rig = test_admission.rig

REFUSED = f"ledger {SLUG} refused: tasks/t1 cannot be claimed"
NAMED = f"the ledger refused its last claim: {REFUSED}"
RETRY_MS = 10 * 60_000


def refuse_claims(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, text: str = REFUSED) -> list[str]:
    """Makes the rig's ledger refuse every claim with the text; the returned list names each task it refused."""
    tried: list[str] = []

    def refused(slug: str, task_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        tried.append(task_id)
        raise LedgerRefused(text)

    monkeypatch.setattr(rig.ledger, "update_task", refused)
    return tried


def refuse_once(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patched:
        refuse_claims(rig, patched)
        with pytest.raises(LedgerRefused):
            rig.admitter.admit(SLUG, ask())


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_claim_the_ledger_refused_is_left_alone_for_ten_minutes_and_named_to_every_hive(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = SimpleNamespace(ms=7_000)
    rig.admitter.clock = lambda: now.ms
    tried = refuse_claims(rig, monkeypatch)
    assert rig.admitter.refusal(SLUG, rig.rows["t1"], "hive-a") == ""
    with pytest.raises(LedgerRefused, match="cannot be claimed"):
        rig.admitter.admit(SLUG, ask())
    assert (rig.store.claimant(SLUG, "t1"), rig.store.agents(SLUG)) == (None, [])
    assert [rig.admitter.refusal(SLUG, rig.rows["t1"], hive) for hive in ("hive-a", "hive-b")] == [NAMED, NAMED]
    now.ms += RETRY_MS - 1
    assert rig.admitter.admit(SLUG, ask(hive="hive-b")) == {hive_admission.HELD: NAMED}
    assert tried == ["t1"]
    now.ms += 1
    assert rig.admitter.refusal(SLUG, rig.rows["t1"], "hive-a") == NAMED
    with pytest.raises(LedgerRefused):
        rig.admitter.admit(SLUG, ask())
    assert tried == ["t1", "t1"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(
    "field",
    [
        "phase",
        "lane",
        "kind",
        "change",
        "repairs",
        "territory",
        "intended_files",
        "ordered",
        "pr_url",
        "branch",
        "awaiting",
        "depends_on",
        "parked_on",
        "enhancement",
    ],
)
def test_a_refused_claim_is_forgotten_once_a_field_it_is_judged_by_changed(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    refuse_once(rig, monkeypatch)
    assert 59 * 60_000 < rig.store.redis.pttl(rig.store.key(SLUG, "claim-refused", "t1")) <= 60 * 60_000
    assert rig.admitter.refusal(SLUG, {**rig.rows["t1"], "comments_count": 3}, "hive-a") == NAMED
    assert rig.admitter.refusal(SLUG, {**rig.rows["t1"], field: "changed"}, "hive-a") == ""


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_claim_that_lands_forgets_the_refused_one(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    refuse_once(rig, monkeypatch)
    rig.admitter.clock = lambda: 7_000 + RETRY_MS
    before = dict(rig.rows["t1"])
    assert rig.admitter.admit(SLUG, ask()) is not None
    assert rig.admitter.refusal(SLUG, before, "hive-a") == ""


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(("since_ms", "expected"), [(60 * 60_000 - 1, NAMED), (60 * 60_000, "")])
def test_a_refused_claim_nobody_tried_again_is_forgotten_after_an_hour(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, since_ms: int, expected: str
) -> None:
    refuse_once(rig, monkeypatch)
    rig.admitter.clock = lambda: 7_000 + since_ms
    assert rig.admitter.refusal(SLUG, rig.rows["t1"], "hive-a") == expected


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_ledger_that_could_not_answer_the_claim_holds_nothing(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_claims(rig, monkeypatch, f"ledger {SLUG}: server refused: 409 conflict")
    with pytest.raises(LedgerRefused):
        rig.admitter.admit(SLUG, ask())
    assert rig.admitter.refusal(SLUG, rig.rows["t1"], "hive-a") == ""
