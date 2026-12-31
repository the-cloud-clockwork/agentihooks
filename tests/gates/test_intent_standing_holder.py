import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import intent, plan_verdicts
from scripts.gates.base import Call, Who
from scripts.gates.verdicts import Verdicts
from scripts.inbox import outbox
from scripts.swarm import naming
from scripts.swarm_ledger import storage

pytestmark = [pytest.mark.unit, pytest.mark.feature("intent-standing-holder")]
SLUG, TASK, NOW = "probe", "standing", 1_000_000
HOLDER = naming.build("engineer", "abcdef", 1)
SUCCESSOR = naming.build("engineer", "abcdef", 2)
MASTER = naming.build("master", "abcdef", 3)
TRACED: dict[str, Any] = {
    "plan_hash": "same-plan",
    "pieces": [{"what": "Deliver the task", "areas": ["delivery.py"], "why": "task", "kept": True}],
}
DONE = Call("Bash", {"command": f"agentihooks swarm {SLUG} done --commit https://github.com/o/r/commit/{'a' * 40}"})


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    row: dict[str, Any] = {"id": TASK, "title": "Deliver the task", "description": "Deliver it", "claimed_by": HOLDER}
    doc = {"overview": "Delivery", "phases": [], "tasks": [row]}
    found = SimpleNamespace(
        row=row, doc=doc, state=Verdicts(SLUG, intent.NAME, tmp_path), calls=0, down=False, messages=[]
    )

    def judged(state: dict[str, Any]) -> dict[str, str]:
        found.calls += 1
        return {
            "verdict": intent.UNCHECKED if found.down else intent.FAIL,
            "reason": "classifier unavailable" if found.down else "missing delivery",
        }

    def trace(at: int = NOW) -> str:
        answer = intent.plan_check(SLUG, doc, TASK, TRACED, "enforce", at, tmp_path)
        assert answer is not None
        return answer["verdict"]

    def closes(holder: str = HOLDER) -> bool:
        who = Who(name=holder, swarm=SLUG, task=TASK)
        return intent.IntentGate().decide(DONE, who, found.state).allowed

    monkeypatch.setattr(intent, "judged", judged)
    monkeypatch.setattr(storage, "read_ledger", lambda *args: doc)
    monkeypatch.setattr(outbox, "post", lambda store, message: found.messages.append(message))
    found.trace, found.closes = trace, closes
    assert trace() == intent.FAIL
    return found


def ruling(text: str, *, by: str = MASTER, at: int = NOW + 1, **fields: Any) -> dict[str, Any]:
    return {"id": "ruling", "by": by, "at": at, "text": text, **fields}


@pytest.mark.feature("intent-standing-holder")
def test_a_successor_is_not_refused_by_the_previous_holders_plan(rig: SimpleNamespace) -> None:
    rig.row["claimed_by"] = SUCCESSOR
    assert rig.closes(SUCCESSOR)
    message = rig.messages[-1]
    assert message.address == SUCCESSOR
    assert message.task == TASK
    assert "trace-plan" in message.text


@pytest.mark.parametrize("text", ["Covered: the delivery meets the task", "In scope: the delivery belongs here"])
@pytest.mark.feature("intent-standing-holder")
def test_a_new_authorized_ruling_stops_the_old_plan_refusal(rig: SimpleNamespace, text: str) -> None:
    rig.row["comments"] = [ruling(text)]
    assert rig.closes()


@pytest.mark.feature("intent-standing-holder")
def test_the_same_holder_without_a_new_ruling_is_still_refused(rig: SimpleNamespace) -> None:
    assert not rig.closes()


@pytest.mark.parametrize(
    "comment",
    [
        ruling("Covered: it is done", by=HOLDER),
        ruling("Covered: it is done", at=NOW - 1),
        ruling("Covered: it is done", at=NOW),
        ruling("Covered: it is done", deleted=True),
        ruling("The delivery is ready"),
    ],
)
@pytest.mark.feature("intent-standing-holder")
def test_a_comment_that_is_not_a_later_ruling_clears_nothing(rig: SimpleNamespace, comment: dict[str, Any]) -> None:
    rig.row["comments"] = [comment]
    assert not rig.closes()


@pytest.mark.feature("intent-standing-holder")
def test_an_amended_ruling_invalidates_the_verdict_it_postdates(rig: SimpleNamespace) -> None:
    rig.row["comments"] = [ruling("Covered: the corrected delivery meets the task", at=NOW - 1, edited_at=NOW + 1)]
    assert rig.closes()


@pytest.mark.feature("intent-standing-holder")
def test_a_successors_trace_asks_for_a_new_judgement_during_an_outage(rig: SimpleNamespace) -> None:
    rig.row["claimed_by"] = SUCCESSOR
    rig.down = True
    assert rig.trace(NOW + 1) == intent.UNCHECKED
    assert rig.calls == 2
    assert rig.closes(SUCCESSOR)


@pytest.mark.feature("intent-standing-holder")
def test_a_ruling_does_not_restore_the_old_refusal_during_an_outage(rig: SimpleNamespace) -> None:
    rig.row["comments"] = [ruling("Covered: the delivery meets the task")]
    rig.down = True
    rig.trace(NOW + 2)
    assert rig.calls == 2
    assert rig.closes()


@pytest.mark.feature("intent-standing-holder")
def test_an_unreadable_task_keeps_the_same_holders_refusal(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "read_ledger", lambda *args: None)
    assert not rig.closes()


@pytest.mark.feature("intent-standing-holder")
def test_a_new_judgement_for_the_current_holder_can_refuse_again(rig: SimpleNamespace) -> None:
    rig.row["claimed_by"] = SUCCESSOR
    assert rig.trace(NOW + 1) == intent.FAIL
    assert rig.calls == 2
    assert rig.state.read(TASK)["holder"] == SUCCESSOR
    assert not rig.closes(SUCCESSOR)


@pytest.mark.feature("intent-standing-holder")
def test_a_legacy_failure_requests_a_fresh_judgement_for_the_live_holder(rig: SimpleNamespace) -> None:
    record = rig.state.read(TASK)
    record.pop("holder")
    rig.state.write(TASK, **record)
    rig.row["claimed_by"] = SUCCESSOR
    assert rig.closes(SUCCESSOR)
    assert rig.messages[-1].address == SUCCESSOR
    assert "trace-plan" in rig.messages[-1].text
    assert rig.trace(NOW + 1) == intent.FAIL
    assert rig.calls == 2
    assert not rig.closes(SUCCESSOR)


@pytest.mark.feature("intent-standing-holder")
@pytest.mark.parametrize("at", [NOW - 1, NOW])
def test_the_current_holders_shared_refusal_survives_tied_or_skewed_clocks(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, at: int
) -> None:
    assert not rig.closes()
    old = rig.state.read(TASK)
    shared = {**old, "holder": SUCCESSOR, "at": at}
    store = SimpleNamespace(
        key=lambda *parts: ":".join(parts), redis=SimpleNamespace(get=lambda key: json.dumps(shared))
    )
    monkeypatch.setattr(plan_verdicts, "_store", lambda: store)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "other-machine")
    state: Any = Verdicts(SLUG, intent.NAME)
    state.write(TASK, **old)
    rig.row["claimed_by"] = SUCCESSOR
    who = Who(name=SUCCESSOR, swarm=SLUG, task=TASK)
    assert not intent.IntentGate().decide(DONE, who, state).allowed
    assert state.read(TASK)["holder"] == SUCCESSOR
    assert not rig.messages
