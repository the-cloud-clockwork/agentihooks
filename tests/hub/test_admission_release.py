from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.swarm import launch_check, preempt
from scripts.swarm.execution import TERMINAL_STATES
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("hub-admission-releases-on-error")
@pytest.mark.parametrize(
    ("owner", "step"),
    [
        pytest.param(admission.Admission, "_continuation", id="continuation"),
        pytest.param(admission.Admission, "_seeds", id="seeds"),
        pytest.param(admission.Admission, "_stack_base", id="stack base"),
        pytest.param(preempt, "attempted", id="preempt note"),
    ],
)
def test_a_step_that_raises_after_the_claim_releases_it_and_the_next_ask_is_admitted(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, owner: Any, step: str
) -> None:
    started: list[Any] = []

    def broken(*_: object, **__: object) -> None:
        started.extend(rig.store.agents(SLUG))
        raise KeyError("")

    with monkeypatch.context() as patched:
        patched.setattr(owner, step, broken)
        with pytest.raises(KeyError):
            rig.admitter.admit(SLUG, ask())

    [agent] = started
    assert rig.store.execution(SLUG, agent.execution_id).state in TERMINAL_STATES
    assert rig.store.agents(SLUG) == []
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.redis.hget(rig.store.key(SLUG, "pending-lives"), "t1") is None
    assert rig.store.redis.get(rig.store.key(SLUG, admission.ADMITTED, "t1", str(ask()["generation"]))) is None
    assert (rig.rows["t1"]["state"], rig.rows["t1"]["claimed_by"]) == ("open", "")

    admitted = rig.admitter.admit(SLUG, ask(generation=rig.rows["t1"]["claim_generation"]))

    assert rig.store.claimant(SLUG, "t1") == admitted["name"] != agent.name
    assert [each.name for each in rig.store.agents(SLUG)] == [admitted["name"]]


@pytest.mark.feature("hub-admission-releases-on-error")
def test_a_release_the_ledger_cannot_take_keeps_the_admission_so_the_hives_reopen_frees_the_task(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_: object, **__: object) -> None:
        raise ConnectionError("ledger down")

    with monkeypatch.context() as patched:

        def broken(*_: object, **__: object) -> None:
            patched.setattr(rig.ledger, "update_task", down)
            raise KeyError("")

        patched.setattr(preempt, "attempted", broken)
        with pytest.raises(ConnectionError, match="^ledger down$"):
            rig.admitter.admit(SLUG, ask())

    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "claimed"

    assert rig.admitter.reopen(SLUG, ask()) is True

    assert (rig.rows["t1"]["state"], rig.rows["t1"]["claimed_by"]) == ("open", "")
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("hub-admission-releases-on-error")
def test_a_launch_check_that_cannot_be_written_stores_no_claim_and_no_execution(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise KeyError("")

    with monkeypatch.context() as patched:
        patched.setattr(launch_check, "begin", broken)
        with pytest.raises(KeyError):
            rig.admitter.admit(SLUG, ask())

    assert (rig.store.claimant(SLUG, "t1"), rig.store.execution_occupants(SLUG)) == (None, {})
    assert (rig.ledger.writes, rig.rows["t1"]["state"]) == ([], "open")
    assert rig.admitter.admit(SLUG, ask())["name"] == rig.store.claimant(SLUG, "t1")
