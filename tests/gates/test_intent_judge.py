"""A direct landing whose plan verdict stands: two landed fix rounds, then the judge of the task, on every machine."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.gates import entry, intent
from scripts.gates.base import Who
from scripts.swarm import hook_redis, ledger_events
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, ME, TASK = "demo", "engineer@a1b2c3-0001", "t-close"
MASTER, SEAT, FRIEND = "master@a1b2c3-0002", "master@demo", "engineer@a1b2c3-0009"
WORKSTATION, HIVE = "workstation", "hive"
NOW = 1_000_000_000
COMMITS = [f"https://github.com/o/r/commit/{letter * 40}" for letter in "abcde"]
LANDING, FIRST, SECOND, THIRD, FOURTH = COMMITS
PIECE = {"what": "Close it", "areas": ["close.py"], "why": "finished work closes", "kept": True}
FINDING = "the planned work may weaken what the phase builds"
WEAKENED = {"verdict": "fail", "reason": FINDING, "weakened": True}
PASSED = {"verdict": "pass", "reason": "serves the phase"}


class Rig:
    """The close of one task on two machines over one store, with GitHub, the inbox and the classifier held here."""

    def __init__(self, tmp_path: Path) -> None:
        self.home, self.acting = tmp_path, WORKSTATION
        self.client = StoreDouble(StoreServer())
        self.answer: dict[str, Any] = WEAKENED
        self.judged = 0
        self.messages: dict[str, str | None] = dict.fromkeys(COMMITS, f"Fix it; task {TASK}")
        self.sent: list[Any] = []
        self.ended: set[str] = set()
        self.comments: list[dict[str, Any]] = []
        self.contract: dict[str, str] = {}

    def judge(self, state: dict[str, Any]) -> dict[str, Any]:
        self.judged += 1
        return PASSED if (state.get("coverage_ruling") or {}).get("lifts_weaken") else self.answer

    def post(self, inbox: Any, message: Any) -> Any:
        self.sent.append(message)
        return SimpleNamespace(id=message.item)

    def agents_named(self, slug: str, names: list[str]) -> list[Any]:
        return [SimpleNamespace(name=name, state="finished" if name in self.ended else "working") for name in names]

    def says(self, by: str, text: str, at: int, **fields: Any) -> None:
        self.comments.append({"id": f"c{len(self.comments)}", "by": by, "text": text, "at": at, **fields})

    def check(self, where: str = WORKSTATION, at: int = NOW, plan: str = "h1") -> tuple[dict[str, Any], Any]:
        """The ledger document and the verdict of the plan before the judge step reads it."""
        self.acting = where
        row = {"id": TASK, "title": "Close", "description": "Close it.", "claimed_by": ME, "comments": self.comments}
        doc = {"overview": "Swarm tooling.", "phases": [], "tasks": [{**row, "contract": self.contract}]}
        return doc, intent.plan_check(SLUG, doc, TASK, {"plan_hash": plan, "pieces": [PIECE]}, "coach", at)

    def trace(self, where: str = WORKSTATION, at: int = NOW, plan: str = "h1") -> dict[str, Any]:
        from scripts.gates import intent_judge

        doc, checked = self.check(where, at, plan)
        store = SimpleNamespace(redis=MagicMock(), agents_named=self.agents_named)
        settled = intent_judge.settle(store, doc, Who(name=ME, swarm=SLUG, task=TASK), checked, at)
        assert settled is not None
        return settled

    def done(self, commit: str, where: str = WORKSTATION) -> tuple[bool, str]:
        self.acting = where
        env = {**os.environ, "AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": ME, "AGENTIHOOKS_SWARM_TASK": TASK}
        command = f"agentihooks swarm {SLUG} done --commit {commit}"
        given = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        self.capture.readouterr()
        passed = entry.main(["intent"], io.StringIO(given), env) == 0
        return passed, self.capture.readouterr().err

    def repaired(self) -> None:
        """A refused landing and two landed repairs."""
        self.trace()
        for commit in (LANDING, FIRST, SECOND):
            self.done(commit)

    def asked(self) -> None:
        """Two landed rounds, the answer of the agent and the question to the judge."""
        self.repaired()
        self.says(ME, "Answer: the check it replaces never ran", NOW + 10)
        self.trace(at=NOW + 11)
        assert len(self.sent) == 1

    capture: Any


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Rig:
    from scripts.inbox import outbox

    found = Rig(tmp_path)
    found.capture = capsys
    monkeypatch.setattr(Path, "home", lambda: tmp_path / found.acting)
    monkeypatch.setattr(hook_redis, "client", lambda environ=None: found.client)
    monkeypatch.setattr(intent, "judged", found.judge)
    monkeypatch.setattr(entry.modes, "swarm_gates", lambda swarm, environ: {"intent": "coach"})
    monkeypatch.setattr(ledger_events, "landed", lambda url: found.messages[url])
    monkeypatch.setattr(outbox, "post", found.post)
    return found


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_landing_without_a_repair_counts_no_round(rig: Rig) -> None:
    rig.trace()
    assert "Run fix round 1 of 2" in rig.done(LANDING)[1]
    assert "Run fix round 1 of 2" in rig.done(LANDING)[1]
    rig.says(ME, "Answer: done", NOW + 10)
    assert "0 of 2" in rig.trace(at=NOW + 11)["next"]
    assert rig.sent == []


@pytest.mark.feature("direct-landing-intent-judge")
@pytest.mark.parametrize("offered", [LANDING, FIRST])
def test_a_repair_landed_before_the_first_refusal_is_explained(rig: Rig, offered: str) -> None:
    assert rig.messages[FIRST] == f"Fix it; task {TASK}"
    rig.trace()
    passed, refusal = rig.done(offered)
    assert not passed
    assert f"Recorded commit links: {offered}." in refusal
    assert f"The first recorded commit {offered} counts no fix round." in refusal
    assert "0 of 2 recorded fix rounds" in refusal
    assert (
        "repairs already on dev, including those before the first refusal, are not discovered automatically" in refusal
    )
    assert "trace-plan to verify" in refusal
    assert "Fix rounds alone do not clear this finding" in refusal
    assert "0 of 2" in rig.trace()["next"]
    assert not rig.done(SECOND)[0]
    assert "1 of 2" in rig.trace()["next"]
    assert rig.sent == []


@pytest.mark.feature("direct-landing-intent-judge")
def test_one_repair_counts_one_round_and_the_same_one_counts_once(rig: Rig) -> None:
    rig.trace()
    rig.done(LANDING)
    assert "Run fix round 2 of 2" in rig.done(FIRST)[1]
    assert "Run fix round 2 of 2" in rig.done(FIRST)[1]
    rig.says(ME, "Answer: done", NOW + 10)
    assert "1 of 2" in rig.trace(at=NOW + 11)["next"]
    assert rig.sent == []


@pytest.mark.feature("direct-landing-intent-judge")
def test_two_repairs_use_both_rounds(rig: Rig) -> None:
    rig.trace()
    rig.done(LANDING)
    rig.done(FIRST)
    passed, told = rig.done(SECOND)
    assert not passed
    assert "Both fix rounds are used" in told
    assert "Answer:" in told


@pytest.mark.feature("direct-landing-intent-judge")
def test_rounds_never_pass_the_task_by_themselves(rig: Rig) -> None:
    rig.check()
    assert not any(rig.done(commit)[0] for commit in COMMITS)
    assert rig.trace(at=NOW + 1)["verdict"] == "fail"


@pytest.mark.feature("direct-landing-intent-judge")
def test_the_judge_gets_the_finding_and_the_answer_once_and_its_word_closes_the_task(rig: Rig) -> None:
    rig.repaired()
    assert "Answer:" in rig.trace(at=NOW + 1)["next"]
    assert rig.sent == []
    rig.says(ME, "Answer: the check it replaces never ran", NOW + 10)
    assert rig.trace(at=NOW + 11)["verdict"] == "fail"
    rig.trace(at=NOW + 12)
    [message] = rig.sent
    assert (message.sender, message.address, message.task) == (ME, SEAT, TASK)
    for part in (FINDING, "the check it replaces never ran", FIRST, SECOND, "Intent met:", "Intent unmet:"):
        assert part in message.text
    assert not rig.done(SECOND)[0]
    rig.says(MASTER, "Intent met: it replaces a check that never ran", NOW + 20)
    settled = rig.trace(at=NOW + 21)
    assert settled["verdict"] == "pass"
    assert MASTER in settled["reason"]
    assert rig.done(SECOND)[0]


@pytest.mark.feature("direct-landing-intent-judge")
def test_the_judge_sends_the_task_back_to_two_new_rounds(rig: Rig) -> None:
    rig.asked()
    rig.says(MASTER, "Intent unmet: the old check still has to run", NOW + 20)
    settled = rig.trace(at=NOW + 21)
    assert settled["verdict"] == "fail"
    assert "the old check still has to run" in settled["reason"]
    for shown in (LANDING, FIRST, SECOND):
        assert "Run fix round 1 of 2" in rig.done(shown)[1]
    refusal = rig.done(THIRD)[1]
    assert "Run fix round 2 of 2" in refusal
    assert f"Recorded commit links: {THIRD}." in refusal
    assert "1 of 2 recorded fix rounds" in refusal
    assert "counts no fix round" not in refusal
    rig.done(FOURTH)
    assert "Answer:" in rig.trace(at=NOW + 22)["next"]
    rig.says(ME, "Answer: it runs now", NOW + 30)
    rig.trace(at=NOW + 31)
    assert len(rig.sent) == 2
    rig.says(MASTER, "Intent met: it runs", NOW + 40)
    assert rig.trace(at=NOW + 41)["verdict"] == "pass"


@pytest.mark.feature("direct-landing-intent-judge")
@pytest.mark.parametrize(
    ("by", "text", "fields"),
    [
        (ME, "Intent met: I am sure", {}),
        (FRIEND, "Intent met: looks fine", {}),
        (MASTER, "Intent met:", {}),
        (MASTER, "In scope: Close it", {}),
        (MASTER, "I read it. Intent met: maybe", {}),
        (MASTER, "Intent met: gone", {"deleted": True}),
        (MASTER, "Intent met: changed by another hand", {"edited_at": NOW + 21}),
    ],
)
def test_nothing_but_the_word_of_the_judge_closes_it(rig: Rig, by: str, text: str, fields: dict[str, Any]) -> None:
    rig.asked()
    rig.says(by, text, NOW + 20, **fields)
    assert rig.trace(at=NOW + 25)["verdict"] == "fail"
    assert not rig.done(SECOND)[0]


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_word_given_before_the_question_does_not_count(rig: Rig) -> None:
    rig.says(MASTER, "Intent met: too early", NOW + 5)
    rig.asked()
    assert rig.trace(at=NOW + 25)["verdict"] == "fail"


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_changed_plan_has_nothing_judged_again_once_the_judge_was_asked(rig: Rig) -> None:
    rig.asked()
    judged, rig.answer = rig.judged, PASSED
    assert rig.trace(at=NOW + 25, plan="h2")["verdict"] == "fail"
    assert rig.judged == judged


@pytest.mark.feature("direct-landing-intent-judge")
def test_the_rounds_outlive_a_changed_plan_that_fails_again(rig: Rig) -> None:
    rig.trace()
    rig.done(LANDING)
    rig.done(FIRST)
    assert rig.trace(at=NOW + 5, plan="h2")["verdict"] == "fail"
    assert "Both fix rounds are used" in rig.done(SECOND)[1]


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_coverage_line_of_the_judge_still_lifts_the_finding(rig: Rig) -> None:
    rig.asked()
    rig.says(MASTER, "Covered: it weakens nothing", NOW + 20)
    assert rig.trace(at=NOW + 25)["verdict"] == "pass"


@pytest.mark.feature("direct-landing-intent-judge")
@pytest.mark.parametrize("message", ["", "Another change; task t-other"])
@pytest.mark.parametrize("commit", [LANDING, SECOND])
def test_a_commit_off_dev_or_of_another_task_is_no_round(rig: Rig, commit: str, message: str) -> None:
    rig.messages[commit] = message
    rig.repaired()
    rig.says(ME, "Answer: done", NOW + 10)
    assert "1 of 2" in rig.trace(at=NOW + 11)["next"]
    assert rig.sent == []


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_github_that_does_not_answer_drops_no_round(rig: Rig) -> None:
    rig.repaired()
    rig.says(ME, "Answer: done", NOW + 10)
    rig.messages[SECOND] = None
    assert "GitHub" in rig.trace(at=NOW + 11)["next"]
    rig.messages[SECOND] = f"Fix it; task {TASK}"
    rig.trace(at=NOW + 12)
    assert len(rig.sent) == 1


@pytest.mark.feature("direct-landing-intent-judge")
@pytest.mark.parametrize(
    ("named", "asked"),
    [
        (FRIEND, FRIEND),
        ("master-2@demo", "master-2@demo"),
        ("the Standards reader", SEAT),
        ("operator", SEAT),
        (ME, SEAT),
        ("master@other", SEAT),
    ],
)
def test_the_question_goes_to_the_judge_of_the_contract_or_the_master_seat(rig: Rig, named: str, asked: str) -> None:
    rig.contract = {"judge": named}
    rig.asked()
    assert rig.sent[0].address == asked


@pytest.mark.feature("direct-landing-intent-judge")
def test_only_the_named_judge_closes_it(rig: Rig) -> None:
    rig.contract = {"judge": FRIEND}
    rig.asked()
    rig.says(MASTER, "Intent met: fine by me", NOW + 20)
    assert rig.trace(at=NOW + 21)["verdict"] == "fail"
    rig.says(FRIEND, "Intent met: I read it", NOW + 30)
    assert rig.trace(at=NOW + 31)["verdict"] == "pass"


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_judge_put_in_the_contract_after_the_fail_is_not_asked(rig: Rig) -> None:
    rig.trace()
    rig.contract = {"judge": FRIEND}
    rig.asked()
    assert rig.sent[0].address == SEAT


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_judge_that_ended_is_replaced_by_the_master_seat(rig: Rig) -> None:
    rig.contract = {"judge": FRIEND}
    rig.asked()
    rig.ended.add(FRIEND)
    rig.trace(at=NOW + 20)
    assert [message.address for message in rig.sent] == [FRIEND, SEAT]
    rig.says(MASTER, "Intent met: fine", NOW + 30)
    assert rig.trace(at=NOW + 31)["verdict"] == "pass"


@pytest.mark.feature("direct-landing-intent-judge")
def test_rounds_question_and_word_count_on_the_other_machine(rig: Rig) -> None:
    rig.trace()
    rig.trace(HIVE)
    rig.done(LANDING)
    rig.done(FIRST, HIVE)
    assert "Both fix rounds are used" in rig.done(SECOND, HIVE)[1]
    rig.says(ME, "Answer: done", NOW + 10)
    rig.trace(HIVE, NOW + 11)
    assert "agentihooks swarm" in rig.done(SECOND)[1]
    rig.says(MASTER, "Intent met: fine", NOW + 20)
    assert rig.trace(HIVE, NOW + 21)["verdict"] == "pass"
    assert rig.done(SECOND)[0]
    assert len(rig.sent) == 1


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_plan_that_passes_asks_nobody(rig: Rig) -> None:
    rig.answer = PASSED
    assert rig.trace() == PASSED
    assert rig.done(FIRST)[0]
    assert rig.sent == []


@pytest.mark.feature("direct-landing-intent-judge")
def test_a_check_that_is_off_settles_nothing() -> None:
    from scripts.gates import intent_judge

    assert intent_judge.settle(None, {"tasks": []}, Who(name=ME, swarm=SLUG, task=TASK), None, NOW) is None
