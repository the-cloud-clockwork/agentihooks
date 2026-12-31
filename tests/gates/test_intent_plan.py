import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from hooks.classifier import ClassifierUnavailable, definitions
from hooks.classifier.result import Answer, DecisionResult
from scripts.gates import Call, Decision, Who, intent, intent_history
from scripts.gates.verdicts import Verdicts

SLUG, ME, TASK = "demo", "engineer@1-1", "t1"
NOW = 1_000_000_000
URL = "https://github.com/o/r/pull/9"
DOC = {
    "overview": "Swarm tooling.",
    "phases": [{"id": "p1", "title": "Swarm runtime fixes", "description": "Defects the running swarm hits."}],
    "tasks": [
        {
            "id": TASK,
            "phase": "p1",
            "title": "Refuse revisionless events",
            "description": "The ledger refuses an event without a revision and the metrics pass skips one.",
            "state": "claimed",
            "claimed_by": ME,
            "proof": {"command": "pytest"},
        }
    ],
}
TRACED = {
    "plan_hash": "h1",
    "pieces": [
        {
            "what": "Refuse revisionless events",
            "areas": ["events.py", "test_events.py"],
            "why": "keep bad rows out",
            "kept": True,
        },
        {"what": "Skip a stored bad event", "areas": ["metrics.py"], "why": "one row never stops a pass", "kept": True},
        {"what": "Recolour the page", "areas": ["palette.css"], "why": "dropped", "kept": False},
    ],
}


def answered(seen=None, **values):
    def decide(state, questions, purpose):
        if seen is not None:
            seen.append((state, questions, purpose))
        return DecisionResult({name: Answer("noul", noul=values.get(name, 0.9)) for name in questions}, "liquid-d1")

    return decide


def plan_check(tmp_path, monkeypatch, seen=None, mode="observe", **values):
    real = intent.judged
    monkeypatch.setattr(intent, "judged", lambda state: real(state, decide=answered(seen, **values)))
    return intent.plan_check(SLUG, DOC, TASK, TRACED, mode, NOW, home=tmp_path)


def log_rows(tmp_path):
    path = tmp_path / SLUG / "gates" / "log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_plan_check_asks_plan_stage_questions_with_no_as_delivered_demand(tmp_path, monkeypatch):
    seen = []
    plan_check(tmp_path, monkeypatch, seen, weakens=0.1)
    [(state, questions, purpose)] = seen
    assert state == {
        "stage": "plan",
        "overview": "Swarm tooling.",
        "phase": "Swarm runtime fixes",
        "phase_intent": "Defects the running swarm hits.",
        "task": "Refuse revisionless events",
        "task_text": "The ledger refuses an event without a revision and the metrics pass skips one.",
        "planned_pieces": [
            "Refuse revisionless events | events.py, test_events.py | keep bad rows out",
            "Skip a stored bad event | metrics.py | one row never stops a pass",
        ],
        "planned_areas": ["events.py", "metrics.py", "test_events.py"],
    }
    assert (list(questions), purpose) == (["aligned", "covers", "weakens"], "intent-check")
    for question in questions.values():
        assert "not built yet" in question.instructions
        assert "as delivered" not in question.instructions


def test_a_fitting_plan_passes_and_records_its_stage_criterion_and_model(tmp_path, monkeypatch):
    assert plan_check(tmp_path, monkeypatch, weakens=0.1) == {
        "verdict": "pass",
        "reason": "the plan serves the phase at probability 0.90 and covers the task at probability 0.90",
    }
    record = Verdicts(SLUG, "intent", tmp_path).read(TASK)
    digest = definitions.load(intent.PLAN).digest
    assert record == {
        "verdict": "pass",
        "reason": "the plan serves the phase at probability 0.90 and covers the task at probability 0.90",
        "at": NOW,
        "phase": "p1",
        "planned": "h1",
        "inputs": intent._fingerprint(DOC, DOC["tasks"][0]),
        "stage": "plan",
        "criterion": None,
        "model": "liquid-d1",
        "definition": "intent-check-plan",
        "definition_digest": digest,
    }
    [history] = [json.loads(line) for line in (tmp_path / SLUG / "gates" / "intent" / "history.jsonl").open()]
    assert (history["stage"], history["definition"], history["model"]) == ("plan", "intent-check-plan", "liquid-d1")
    assert list(json.loads(history["classifier_input"])["questions"]) == ["aligned", "covers", "weakens"]
    assert log_rows(tmp_path) == []


def test_task_text_rewrites_invalidate_the_intent_plan_verdict(tmp_path, monkeypatch):
    doc = json.loads(json.dumps(DOC))
    seen = []

    def judge(state):
        seen.append(state)
        return {"verdict": "pass", "reason": state["task"] + ": " + state["task_text"]}

    monkeypatch.setattr(intent, "judged", judge)
    task = doc["tasks"][0]
    for at, field in enumerate(("title", "description"), 1):
        before = intent.plan_check(SLUG, doc, TASK, TRACED, "observe", at, home=tmp_path)
        task[field] += " rewritten"
        after = intent.plan_check(SLUG, doc, TASK, TRACED, "observe", at + 10, home=tmp_path)
        assert after != before
        assert after["reason"] == task["title"] + ": " + task["description"]
        stored = Verdicts(SLUG, "intent", tmp_path).read(TASK)
        assert stored["at"] == at + 10
        count = len(seen)
        assert intent.plan_check(SLUG, doc, TASK, TRACED, "observe", at + 20, home=tmp_path) == after
        assert len(seen) == count
    assert len(seen) == 3


def phaseless(phase: str) -> dict[str, Any]:
    return {**DOC, "tasks": [{**DOC["tasks"][0], "phase": phase}]}


def judges_on_task_text(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
    task = DOC["tasks"][0]
    judged_on_task = (state["phase"], state["phase_intent"]) == (task["title"], task["description"])
    serves = judged_on_task and "Refuse revisionless events" in state["planned_pieces"][0]
    values = {"aligned": 0.9 if serves else 0.2, "weakens": 0.1}
    return DecisionResult({name: Answer("noul", noul=values.get(name, 0.9)) for name in questions}, "liquid-d1")


@pytest.mark.feature("intent-check-task-without-phase")
@pytest.mark.parametrize("phase", ["", "gone"])
def test_a_plan_of_a_task_without_a_phase_is_judged_on_the_task_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    real = intent.judged
    monkeypatch.setattr(intent, "judged", lambda state: real(state, decide=judges_on_task_text))
    checked = intent.plan_check(SLUG, phaseless(phase), TASK, TRACED, "enforce", NOW, home=tmp_path)
    assert checked["verdict"] == "pass"


@pytest.mark.feature("intent-check-task-without-phase")
def test_a_plan_that_does_not_serve_its_task_without_a_phase_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = intent.judged
    monkeypatch.setattr(intent, "judged", lambda state: real(state, decide=judges_on_task_text))
    other = {"plan_hash": "h2", "pieces": [{**TRACED["pieces"][2], "kept": True}]}
    checked = intent.plan_check(SLUG, phaseless(""), TASK, other, "enforce", NOW, home=tmp_path)
    assert checked["verdict"] == "fail"
    assert "Plan work that serves Refuse revisionless events: The ledger refuses an event" in checked["reason"]
    assert Verdicts(SLUG, "intent", tmp_path).read(TASK)["criterion"] == "phase"


@pytest.mark.feature("intent-check-task-without-phase")
def test_a_fail_stored_on_an_empty_phase_text_is_judged_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc, task = phaseless(""), DOC["tasks"][0]
    old = hashlib.sha256(json.dumps([task["title"], task["description"], None, None, {}]).encode()).hexdigest()
    fields = {"phase": "", "planned": TRACED["plan_hash"], "inputs": old}
    Verdicts(SLUG, "intent", tmp_path).write(TASK, "fail", "judged on an empty phase", NOW, **fields)
    monkeypatch.setattr(intent, "judged", lambda state: {"verdict": "pass", "reason": state["phase_intent"]})
    checked = intent.plan_check(SLUG, doc, TASK, TRACED, "enforce", NOW + 1, home=tmp_path)
    assert checked == {"verdict": "pass", "reason": task["description"]}


def test_a_plan_serving_another_phase_fails_on_phase_fit(tmp_path, monkeypatch):
    checked = plan_check(tmp_path, monkeypatch, aligned=0.05, covers=0.1, weakens=0.1)
    assert checked["verdict"] == "fail"
    assert checked["reason"].startswith(
        "the plan may not serve the phase: it serves it at probability 0.05, under 0.3; the plan may leave out what "
        "the task asks: it covers it at probability 0.10, under 0.3; What would meet intent: Plan work that serves "
        "Swarm runtime fixes: Defects the running swarm hits., and covers Refuse revisionless events:"
    )
    assert Verdicts(SLUG, "intent", tmp_path).read(TASK)["criterion"] == "phase"
    assert [(row["kind"], row["reason"]) for row in log_rows(tmp_path)] == [("observe", checked["reason"])]


def test_a_fitting_plan_that_misses_the_task_fails_on_coverage_not_phase(tmp_path, monkeypatch):
    checked = plan_check(tmp_path, monkeypatch, mode="enforce", covers=0.2, weakens=0.1)
    assert checked["reason"].startswith("the plan may leave out what the task asks: it covers it at probability 0.20")
    assert Verdicts(SLUG, "intent", tmp_path).read(TASK)["criterion"] == "coverage"
    assert [row["kind"] for row in log_rows(tmp_path)] == ["deny"]


def test_a_weakening_plan_fails_on_weakens(tmp_path, monkeypatch):
    checked = plan_check(tmp_path, monkeypatch, weakens=0.8)
    assert checked["reason"].startswith("the planned work may weaken what the phase builds, at probability 0.80")
    assert Verdicts(SLUG, "intent", tmp_path).read(TASK)["criterion"] == "weakens"


def test_the_plan_chunk_is_judged_as_a_plan(tmp_path):
    state = {
        "stage": "plan",
        "task": "T",
        "task_text": "do",
        "phase": "P",
        "phase_intent": "use",
        "plan_lines": "1-1",
        "plan_chunk": "row\n",
    }
    answer = intent.judged(state, decide=answered(weakens=0.1, underdelivers=0.1, overdelivers=0.7))
    assert (answer["verdict"], answer["criterion"]) == ("fail", "chunk")
    assert answer["reason"] == (
        "the plan may add scope plan lines 1-1 do not ask for, at probability 0.70; What would meet intent: Plan work "
        'that serves P: use, and covers T: do. Remove the scope beyond plan lines 1-1, which ask only for line 1 "row".'
    )
    questions = intent.questions_for(state)
    assert list(questions) == ["aligned", "covers", "weakens", "underdelivers", "overdelivers", "misses_line_1"]
    assert questions["misses_line_1"].instructions == 'Does the plan leave out what plan line 1 asks for: "row"?'


def test_the_delivered_judge_asks_phase_fit_apart_from_delivery():
    questions = intent.questions_for({"task": "T"})
    assert list(questions) == ["usable", "aligned", "delivers", "reachable", "weakens"]
    assert questions["aligned"].instructions.startswith("Judge phase fit apart from completeness.")


def test_a_fitting_change_that_is_not_usable_yet_fails_on_delivery_not_phase():
    answer = intent.judged({}, decide=answered(usable=0.2, aligned=0.95, weakens=0.1))
    assert (answer["verdict"], answer["criterion"], answer["stage"]) == ("fail", "delivery", "delivered")
    assert answer["reason"] == (
        "the change fits the phase at probability 0.95, and the phase can use it as delivered at probability 0.20, "
        "under 0.3: a delivery shortfall, not a phase mismatch"
    )


def test_a_change_serving_another_phase_fails_on_phase():
    answer = intent.judged({}, decide=answered(usable=0.1, aligned=0.1, weakens=0.1))
    assert (answer["verdict"], answer["criterion"]) == ("fail", "phase")
    assert answer["reason"] == (
        "the change may not fit the phase: it fits at probability 0.10, under 0.3, and the phase can use it at "
        "probability 0.10"
    )


def test_a_usable_change_keeps_its_pass_whatever_the_phase_fit():
    answer = intent.judged({}, decide=answered(usable=0.9, aligned=0.1, weakens=0.1))
    assert (answer["verdict"], answer["criterion"]) == ("pass", None)


class Ledger:
    def update_task(self, slug, task_id, fields, by="swarm"):
        pass

    def comment(self, slug, task_id, text, by):
        pass


class Mail:
    master = "master"

    def engineer(self, task):
        return "seat"

    def send(self, key, address, text, ref=""):
        return []


def test_the_tick_records_the_failed_criterion_of_a_delivered_change(tmp_path):
    task = {**DOC["tasks"][0], "state": "pr", "pr_url": URL}
    doc = {**DOC, "tasks": [task]}
    view = {"title": "Refuse revisionless events", "body": "Closes 1", "files": ["events.py"]}

    def ask(state):
        return intent.judged(state, decide=answered(usable=0.2, aligned=0.95, weakens=0.1))

    intent.Check(SLUG, "observe", NOW, Ledger(), Mail(), lambda url: view, ask, home=tmp_path).run(doc)
    record = Verdicts(SLUG, "intent", tmp_path).read(TASK)
    assert (record["verdict"], record["criterion"], record["stage"], record["model"]) == (
        "fail",
        "delivery",
        "delivered",
        "liquid-d1",
    )
    [history] = [json.loads(line) for line in (tmp_path / SLUG / "gates" / "intent" / "history.jsonl").open()]
    assert (history["criterion"], history["definition"]) == ("delivery", "intent-check")


def test_the_plan_state_passes_through_the_history_bounds():
    state = intent_history.prepare(
        intent.plan_state(DOC, DOC["tasks"][0], [row for row in TRACED["pieces"] if row["kept"]])
    )
    assert state["stage"] == "plan"
    assert "pull_request_title" not in state


PLAN = {"stage": "plan", "task": "T", "task_text": "do", "phase": "P", "phase_intent": "use"}
CHUNK = {"plan_lines": "1-1", "plan_chunk": "row\n"}


def test_the_plan_fail_line_and_weaken_line_hold_at_their_exact_values():
    passed = intent.judged(PLAN, decide=answered(aligned=0.3, covers=0.3, weakens=0.49))
    assert (passed["verdict"], passed["criterion"]) == ("pass", None)
    weakened = intent.judged(PLAN, decide=answered(weakens=0.5))
    assert (weakened["verdict"], weakened["criterion"]) == ("fail", "weakens")


def test_a_passing_plan_cites_the_plan_lines_it_judged():
    answer = intent.judged({**PLAN, **CHUNK}, decide=answered(weakens=0.1, underdelivers=0.1, overdelivers=0.1))
    assert answer["reason"] == (
        "the plan serves the phase at probability 0.90 and covers the task at probability 0.90, "
        "judged against plan lines 1-1"
    )


def test_a_plan_missing_a_chunk_line_names_the_line_the_plan_leaves_out():
    decide = answered(weakens=0.1, underdelivers=0.7, overdelivers=0.1, misses_line_1=0.7)
    answer = intent.judged({**PLAN, **CHUNK}, decide=decide)
    assert answer["reason"].endswith('Deliver what plan lines 1-1 ask for and the plan leaves out: line 1 "row".')


def test_a_change_fitting_the_phase_exactly_at_the_line_fails_on_delivery():
    answer = intent.judged({}, decide=answered(usable=0.1, aligned=0.3, weakens=0.1))
    assert answer["criterion"] == "delivery"


def test_a_usable_change_that_fails_names_weakens_or_its_plan_chunk():
    assert intent.judged({}, decide=answered(usable=0.9, weakens=0.5))["criterion"] == "weakens"
    state = {"task": "T", "task_text": "do", "phase": "P", "phase_intent": "use", **CHUNK}
    decide = answered(usable=0.9, weakens=0.1, underdelivers=0.1, overdelivers=0.7)
    assert intent.judged(state, decide=decide)["criterion"] == "chunk"


def test_every_early_answer_names_its_stage(monkeypatch):
    assert intent.judged({"task_part": "tests-first"}) == {
        "verdict": "fail",
        "reason": "the tests first part requires a complete pull request diff to judge gate behaviour",
        "stage": "tests-first",
        "criterion": "tests-first",
    }
    assert intent.judged({"plan_lines": "1-2", "plan_chunk": None}) == {
        "verdict": "unchecked",
        "reason": "the plan chunk for lines 1-2 could not be read",
        "stage": "delivered",
    }

    def down(state, questions, purpose):
        raise ClassifierUnavailable("down")

    assert intent.judged({}, decide=down) == {
        "verdict": "unchecked",
        "reason": "the classifier did not answer",
        "stage": "delivered",
    }
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_INTENT_CHECK_FAIL", "x")
    assert intent.judged({}, decide=answered()) == {
        "verdict": "fail",
        "reason": "the intent definition is invalid: threshold fail must be between zero and one",
        "stage": "delivered",
    }


def test_a_tests_first_part_is_judged_whatever_its_plan_chunk():
    seen = []
    state = {"task_part": "tests-first", "pull_request_diff": "", "plan_lines": "1-2", "plan_chunk": None}
    answer = intent.judged(state, decide=answered(seen))
    assert (answer["verdict"], answer["criterion"], answer["stage"], len(seen)) == (
        "fail",
        "tests-first",
        "tests-first",
        1,
    )


MASTER = "master@a1b2c3-0001"
RULING = "In scope: Skip a stored bad event"
DONE = Call("Bash", {"command": f"agentihooks swarm {SLUG} done --commit https://github.com/o/r/commit/abc"})


def ruling(by: str = MASTER, at: int = NOW + 5, text: str = RULING, **fields: Any) -> dict[str, Any]:
    return {"id": f"c-{at}", "by": by, "at": at, "text": text, **fields}


def commented(*comments: dict[str, Any]) -> dict[str, Any]:
    return {**DOC, "tasks": [{**DOC["tasks"][0], "comments": list(comments)}]}


class Scope:
    """A classifier that finds the plan outside the phase until its question reads a ruling that names the piece."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = tmp_path
        self.calls = 0
        self.down = False
        self.answers: dict[str, float] = {"weakens": 0.1}
        real = intent.judged
        monkeypatch.setattr(intent, "judged", lambda state: real(state, decide=self.decide))

    def decide(self, state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        self.calls += 1
        if self.down:
            raise ClassifierUnavailable("down")
        ruled = RULING in state.get("scope_rulings", []) and "scope_rulings" in questions["aligned"].instructions
        values = {"aligned": 0.9 if ruled else 0.1, **self.answers}
        return DecisionResult({name: Answer("noul", noul=values.get(name, 0.9)) for name in questions}, "liquid-d1")

    def check(self, *comments: dict[str, Any], traced: dict[str, Any] = TRACED, now: int = NOW) -> str:
        checked = intent.plan_check(SLUG, commented(*comments), TASK, traced, "enforce", now, home=self.home)
        assert checked is not None
        return checked["verdict"]

    def done(self) -> Decision:
        who = Who(name=ME, swarm=SLUG, lane="eng", task=TASK)
        return intent.IntentGate().decide(DONE, who, Verdicts(SLUG, "intent", self.home))


@pytest.fixture
def scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scope:
    return Scope(tmp_path, monkeypatch)


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("by", [MASTER, "slave@a1b2c3-0002", "master-2@a1b2c3-0003", "operator"])
def test_a_scope_ruling_clears_the_scope_finding_that_refused_done(scope: Scope, by: str) -> None:
    assert scope.check() == "fail"
    refused = scope.done()
    assert not refused.allowed
    assert f"agentihooks swarm {SLUG} trace-plan" in refused.reason
    assert scope.check(ruling(by)) == "pass"
    assert scope.done().allowed


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("missing", [{"covers": 0.1}, {"covers": 0.1, "aligned": 0.9}])
def test_a_scope_ruling_does_not_clear_missing_work(scope: Scope, missing: dict[str, float]) -> None:
    scope.answers |= missing
    assert scope.check() == "fail"
    scope.answers = {"weakens": 0.1}
    assert scope.check(ruling()) == "fail"
    assert not scope.done().allowed
    assert scope.calls == 1


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_scope_ruling_does_not_clear_a_weakened_gate(scope: Scope) -> None:
    first, second, _ = TRACED["pieces"]
    scope.answers["weakens"] = 0.5
    assert scope.check(traced={**TRACED, "pieces": [first, {**second, "kept": False}]}) == "fail"
    scope.answers["weakens"] = 0.1
    assert scope.check(ruling()) == "fail"
    assert not scope.done().allowed
    assert scope.calls == 1


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_scope_ruling_does_not_clear_plan_lines_left_out() -> None:
    def judged(under: float, over: float) -> dict[str, Any]:
        decide = answered(weakens=0.1, underdelivers=under, overdelivers=over)
        return intent.judged({**PLAN, **CHUNK}, decide=decide)

    left_out, added = judged(under=0.5, over=0.1), judged(under=0.1, over=0.5)
    assert (left_out["verdict"], left_out["missing_work"]) == ("fail", True)
    assert (added["verdict"], "missing_work" in added) == ("fail", False)


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_missing_work_fail_is_judged_again_once_a_ruling_brings_a_cut_piece_back(scope: Scope) -> None:
    first, second, _ = TRACED["pieces"]
    cut = {**TRACED, "pieces": [first, {**second, "kept": False}]}
    scope.answers["covers"] = 0.1
    assert scope.check(traced=cut) == "fail"
    scope.answers["covers"] = 0.9
    assert scope.check(ruling()) == "pass"


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize(
    "comment",
    [ruling("engineer@a1b2c3-0004"), ruling(deleted=True), ruling(text="Good work, land it.")],
    ids=["engineer", "deleted", "unmarked"],
)
def test_a_comment_that_rules_nothing_clears_nothing(scope: Scope, comment: dict[str, Any]) -> None:
    assert [scope.check(), scope.check(comment)] == ["fail", "fail"]
    assert not scope.done().allowed
    assert scope.calls == 1


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_ruling_is_judged_once_and_again_when_it_is_amended(scope: Scope) -> None:
    other = ruling(text="In scope: something else")
    assert [scope.check(other), scope.check(other)] == ["fail", "fail"]
    assert scope.calls == 1
    assert scope.check(ruling(edited_at=NOW + 7)) == "pass"
    assert scope.calls == 2


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_ruling_without_a_time_is_judged(scope: Scope) -> None:
    untimed = {"id": "c-0", "by": MASTER, "text": RULING}
    assert [scope.check(), scope.check(untimed)] == ["fail", "pass"]


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_stored_pass_stands_when_a_ruling_lands(scope: Scope) -> None:
    scope.answers["aligned"] = 0.9
    assert scope.check() == "pass"
    scope.answers["aligned"] = 0.1
    assert (scope.check(ruling()), scope.calls) == ("pass", 1)


@pytest.mark.feature("intent-check-scope-ruling")
def test_an_unanswered_scope_rejudge_replaces_the_old_refusal(scope: Scope) -> None:
    assert scope.check() == "fail"
    scope.down = True
    assert scope.check(ruling()) == "unchecked"
    assert scope.done().allowed
    assert Verdicts(SLUG, "intent", scope.home).read(TASK)["verdict"] == "unchecked"
    assert log_rows(scope.home)[-1]["kind"] == "count"
    scope.down = False
    assert scope.check(ruling(at=NOW + 20)) == "pass"


@pytest.mark.feature("intent-check-scope-ruling")
def test_only_the_scope_questions_read_the_rulings() -> None:
    questions = intent.questions_for({**PLAN, **CHUNK})
    reading = [name for name, question in questions.items() if "scope_rulings" in question.instructions]
    assert reading == ["aligned", "overdelivers"]


REASON = "the live roll in the proof is what the task asks for"


def covering(by: str = MASTER, at: int = NOW + 5, text: str = f"Covered: {REASON}", **fields: Any) -> dict[str, Any]:
    return ruling(by, at, text, **fields)


@pytest.fixture
def low(scope: Scope) -> Scope:
    """A plan inside the phase whose coverage alone the classifier scores too low."""
    scope.answers |= {"aligned": 0.9, "covers": 0.1}
    return scope


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize("by", [MASTER, "slave@a1b2c3-0002", "master-2@a1b2c3-0003", "operator"])
def test_a_front_door_ruling_clears_the_low_coverage_that_refused_done(low: Scope, by: str) -> None:
    assert low.check() == "fail"
    assert "Covered:" in low.done().reason
    assert low.check(covering(by)) == "pass"
    assert low.done().allowed
    record = Verdicts(SLUG, "intent", low.home).read(TASK)
    assert record is not None
    assert record["covered"] == {"id": f"c-{NOW + 5}", "by": by, "at": NOW + 5, "reason": REASON}
    assert record["reason"] == (
        "the plan serves the phase at probability 0.90 and covers the task at probability 0.10; "
        f"{by} ruled that the plan covers the task: {REASON}"
    )
    assert "missing_work" not in record


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize(
    "comments",
    [
        [],
        [covering("engineer@a1b2c3-0004")],
        [covering(ME)],
        [covering("ci@a1b2c3-0005")],
        [covering(deleted=True)],
        [covering(text="Covered:  ")],
        [covering(text="All of it is covered: land it.")],
        [covering(at=NOW - 5)],
        [ruling()],
    ],
    ids=["none", "engineer", "claimant", "ci", "deleted", "no reason", "unmarked", "before the fail", "scope only"],
)
def test_a_low_coverage_without_a_front_door_ruling_stays_refused(low: Scope, comments: list[dict[str, Any]]) -> None:
    assert [low.check(), low.check(*comments)] == ["fail", "fail"]
    assert not low.done().allowed
    assert low.calls == 1


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_holds_only_for_the_plan_it_was_given_on(low: Scope) -> None:
    changed = {**TRACED, "plan_hash": "h2"}
    given = covering()
    assert [low.check(), low.check(given, traced=changed, now=NOW + 10)] == ["fail", "fail"]
    assert low.check(given, traced=changed, now=NOW + 20) == "fail"
    assert not low.done().allowed
    assert low.check(given, covering(at=NOW + 30), traced=changed, now=NOW + 40) == "pass"


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_clears_no_other_finding(low: Scope) -> None:
    low.answers["aligned"] = 0.1
    assert [low.check(), low.check(covering())] == ["fail", "fail"]
    assert not low.done().allowed


@pytest.fixture
def weak(scope: Scope) -> Scope:
    """A plan that serves the phase and covers the task, which the classifier finds to weaken the phase."""
    scope.answers |= {"aligned": 0.9, "weakens": 0.7}
    return scope


def reaching(*areas: str) -> dict[str, Any]:
    first, *rest = TRACED["pieces"]
    return {**TRACED, "pieces": [{**first, "areas": list(areas)}, *rest]}


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize("by", [MASTER, "slave@a1b2c3-0002", "master-2@a1b2c3-0003", "operator"])
@pytest.mark.parametrize("covers", [0.9, 0.1])
def test_a_front_door_ruling_lifts_the_weaken_fault_that_refused_done(weak: Scope, by: str, covers: float) -> None:
    weak.answers["covers"] = covers
    assert weak.check() == "fail"
    assert "Covered:" in weak.done().reason
    assert weak.check(covering(by), now=NOW + 10) == "pass"
    assert weak.done().allowed
    record = Verdicts(SLUG, "intent", weak.home).read(TASK)
    assert record is not None
    assert record["covered"] == {"id": f"c-{NOW + 5}", "by": by, "at": NOW + 5, "reason": REASON}
    assert record["reason"] == (
        f"the plan serves the phase at probability 0.90 and covers the task at probability {covers:.2f}; "
        f"{by} ruled that the plan covers the task: {REASON}; that ruling lifts the finding that the planned work may "
        "weaken what the phase builds, at probability 0.70"
    )
    assert "weakened" not in record
    assert weak.check(covering(by), now=NOW + 20) == "pass"
    assert weak.calls == 2


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize(
    "comments",
    [
        [],
        [covering("engineer@a1b2c3-0004")],
        [covering(ME)],
        [covering("ci@a1b2c3-0005")],
        [covering(deleted=True)],
        [covering(text="Covered:  ")],
        [covering(at=NOW - 5)],
        [ruling()],
    ],
    ids=["none", "engineer", "claimant", "ci", "deleted", "no reason", "before the fail", "scope only"],
)
def test_a_weaken_fault_without_a_front_door_ruling_stands(weak: Scope, comments: list[dict[str, Any]]) -> None:
    assert weak.check() == "fail"
    weak.answers["weakens"] = 0.1
    assert weak.check(*comments, now=NOW + 10) == "fail"
    assert not weak.done().allowed
    assert weak.calls == 1


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_ruling_on_a_weaken_fault_holds_only_for_the_plan_it_was_given_on(weak: Scope) -> None:
    changed = {**TRACED, "plan_hash": "h2"}
    given = covering()
    assert [weak.check(), weak.check(given, traced=changed, now=NOW + 10)] == ["fail", "fail"]
    assert weak.check(given, traced=changed, now=NOW + 20) == "fail"
    assert weak.check(given, covering(at=NOW + 30), traced=changed, now=NOW + 40) == "pass"


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize(
    "area",
    [
        "scripts/gates/intent.py",
        "scripts/gates",
        "scripts",
        "./scripts/swarm/../gates/build.py",
        "agentihooks:scripts/gates/intent.py",
        "agentihooks: scripts/gates/intent.py",
        "agentihooks/scripts/gates/intent.py",
        "agentihooks/scripts",
        "scripts/ci_prepush/run.py",
        "scripts/gate_modes.py",
        "scripts/type_gate.py",
        ".semgrep-guards/rule.yml",
        ".github/workflows/test.yml",
        ".",
    ],
)
def test_a_plan_that_touches_the_gates_stays_weakened_until_the_ruling_names_it(weak: Scope, area: str) -> None:
    traced = reaching("events.py", area)
    assert weak.check(traced=traced) == "fail"
    weak.answers["weakens"] = 0.1
    unnamed = covering()
    assert weak.check(unnamed, traced=traced, now=NOW + 10) == "fail"
    refused = weak.done()
    assert not refused.allowed
    assert "only when it says weaken" in refused.reason
    assert lines_named(refused) == [COVERED_LINE]
    assert weak.calls == 1
    weak.answers["weakens"] = 0.7
    named = covering(at=NOW + 20, text="Covered: It does not Weaken the gate, it repairs it.")
    assert weak.check(unnamed, named, traced=traced, now=NOW + 30) == "pass"
    assert weak.done().allowed


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize("area", ["scripts/gateway.py", "docs/reference/scripts/gates.md", "scripts/swarm_v2/fence.py"])
def test_a_path_beside_the_gates_is_no_gate(weak: Scope, area: str) -> None:
    traced = reaching(area)
    assert [weak.check(traced=traced), weak.check(covering(), traced=traced, now=NOW + 10)] == ["fail", "pass"]


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_task_whose_territory_holds_a_gate_stays_weakened_until_the_ruling_names_it(weak: Scope) -> None:
    def check(*comments: dict[str, Any], now: int) -> str:
        doc = commented(*comments)
        doc["tasks"][0]["territory"] = ["scripts/gates/intent.py"]
        checked = intent.plan_check(SLUG, doc, TASK, TRACED, "enforce", now, home=weak.home)
        assert checked is not None
        return checked["verdict"]

    named = covering(at=NOW + 20, text="Covered: it weakens nothing")
    verdicts = [check(now=NOW), check(covering(), now=NOW + 10), check(covering(), named, now=NOW + 30)]
    assert verdicts == ["fail", "fail", "pass"]


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_weaken_fault_first_seen_under_a_ruling_on_a_gate_plan_is_held(low: Scope) -> None:
    traced = reaching("scripts/gates/intent.py")
    assert low.check(traced=traced) == "fail"
    low.answers["weakens"] = 0.7
    assert low.check(covering(), traced=traced, now=NOW + 10) == "fail"
    record = Verdicts(SLUG, "intent", low.home).read(TASK)
    assert record is not None
    assert (record["weakened"], "missing_work" in record) == (True, False)


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_weaken_fail_stored_beside_its_ruling_is_judged_again(weak: Scope) -> None:
    assert weak.check() == "fail"
    verdicts = Verdicts(SLUG, "intent", weak.home)
    stored = verdicts.read(TASK)
    assert stored is not None
    held = {"id": f"c-{NOW + 5}", "by": MASTER, "at": NOW + 5, "reason": REASON}
    kept = {key: stored[key] for key in ("phase", "planned", "inputs", "weakened")}
    verdicts.write(TASK, "fail", stored["reason"], NOW + 10, **kept, covered=held)
    assert weak.check(covering(), now=NOW + 20) == "pass"


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_is_judged_once_and_kept_when_a_scope_ruling_follows(low: Scope) -> None:
    del low.answers["aligned"]
    given = covering()
    assert [low.check(), low.check(given, now=NOW + 10), low.check(given, now=NOW + 20)] == ["fail"] * 3
    assert low.calls == 2
    assert low.check(given, ruling(at=NOW + 30), now=NOW + 40) == "pass"


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_taken_back_before_the_pass_clears_nothing(low: Scope) -> None:
    del low.answers["aligned"]
    assert [low.check(), low.check(covering())] == ["fail", "fail"]
    assert low.check(covering(deleted=True), ruling(at=NOW + 6)) == "fail"


@pytest.mark.feature("intent-check-coverage-ruling")
def test_an_unanswered_coverage_rejudge_replaces_the_old_refusal(low: Scope) -> None:
    assert low.check() == "fail"
    low.down = True
    assert low.check(covering(), now=NOW + 10) == "unchecked"
    assert low.done().allowed
    assert Verdicts(SLUG, "intent", low.home).read(TASK)["verdict"] == "unchecked"
    low.down = False
    assert low.check(covering(at=NOW + 20), now=NOW + 20) == "pass"


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_clears_plan_lines_left_out_and_no_added_scope() -> None:
    def judged(over: float) -> dict[str, Any]:
        decide = answered(weakens=0.1, underdelivers=0.9, overdelivers=over)
        return intent.judged({**PLAN, **CHUNK, "coverage_ruling": {"by": MASTER, "reason": REASON}}, decide=decide)

    cleared, added = judged(over=0.1), judged(over=0.5)
    assert (cleared["verdict"], "missing_work" in cleared) == ("pass", False)
    assert (added["verdict"], "missing_work" in added) == ("fail", False)
    assert "leave out" not in added["reason"] and "leaves out" not in added["reason"]


SCOPE_LINE, COVERED_LINE = "In scope:", "Covered:"


@pytest.fixture
def cited(scope: Scope, monkeypatch: pytest.MonkeyPatch) -> Scope:
    """A plan judged against its plan lines, in which the classifier finds no fault."""
    real = intent.plan_state

    def state(*given: Any) -> dict[str, Any]:
        return {**real(*given), **CHUNK}

    monkeypatch.setattr(intent, "plan_state", state)
    scope.answers |= {"aligned": 0.9, "underdelivers": 0.1, "overdelivers": 0.1}
    return scope


def lines_named(refused: Decision) -> list[str]:
    assert not refused.allowed
    return [line for line in (SCOPE_LINE, COVERED_LINE) if line in refused.reason]


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("found", [{"overdelivers": 0.9}, {"aligned": 0.1}], ids=["added scope", "outside the phase"])
def test_a_refusal_for_added_scope_asks_for_the_scope_line_alone(cited: Scope, found: dict[str, float]) -> None:
    cited.answers |= found
    assert cited.check() == "fail"
    assert lines_named(cited.done()) == [SCOPE_LINE]


@pytest.mark.feature("intent-check-coverage-ruling")
@pytest.mark.parametrize(
    "found",
    [{"covers": 0.1}, {"underdelivers": 0.9}, {"weakens": 0.7}],
    ids=["missing work", "plan lines left out", "weakened phase"],
)
def test_a_refusal_for_missing_work_or_a_weakened_phase_asks_for_the_covered_line_alone(
    cited: Scope, found: dict[str, float]
) -> None:
    cited.answers |= found
    assert cited.check() == "fail"
    assert lines_named(cited.done()) == [COVERED_LINE]


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("found", [{"covers": 0.1}, {"weakens": 0.7}], ids=["missing work", "weakened phase"])
def test_a_refusal_with_findings_of_both_kinds_names_both_lines(cited: Scope, found: dict[str, float]) -> None:
    cited.answers |= {"overdelivers": 0.9, **found}
    assert cited.check() == "fail"
    assert lines_named(cited.done()) == [SCOPE_LINE, COVERED_LINE]


@pytest.mark.feature("intent-check-scope-ruling")
def test_a_scope_fail_stored_without_its_mark_asks_for_the_scope_line(cited: Scope) -> None:
    cited.answers["overdelivers"] = 0.9
    assert cited.check() == "fail"
    verdicts = Verdicts(SLUG, "intent", cited.home)
    stored = verdicts.read(TASK)
    assert stored is not None
    kept = {key: stored[key] for key in ("phase", "planned", "inputs", "criterion")}
    verdicts.write(TASK, "fail", stored["reason"], NOW, **kept)
    assert lines_named(cited.done()) == [SCOPE_LINE]
