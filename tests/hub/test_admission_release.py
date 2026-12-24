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
        pytest.param(launch_check, "begin", id="launch check"),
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
    assert rig.store.redis.get(rig.store.key(SLUG, admission.ADMITTED, "t1", "0")) is None
    assert (rig.rows["t1"]["state"], rig.rows["t1"]["claimed_by"]) == ("open", "")

    admitted = rig.admitter.admit(SLUG, ask(generation=rig.rows["t1"]["claim_generation"]))

    assert rig.store.claimant(SLUG, "t1") == admitted["name"] != agent.name
    assert [each.name for each in rig.store.agents(SLUG)] == [admitted["name"]]
