from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from hooks.classifier import ClassifierUnavailable
from hooks.classifier.result import Answer, DecisionResult
from scripts.gates import intent
from scripts.gates.verdicts import Verdicts
from tests.gates.test_intent import DOC, ME, NOW, PR, SLUG, TASK, URL, Ledger, Mail

RULING = "In scope: Add the intent gate to this phase."


def ruling(by: str = "master@demo", at: int = NOW + 5, **fields: Any) -> dict[str, Any]:
    return {"id": "scope", "by": by, "at": at, "text": RULING, **fields}


def document(*comments: dict[str, Any]) -> dict[str, Any]:
    return {**DOC, "tasks": [{**DOC["tasks"][0], "comments": list(comments)}]}


class PullRuling:
    def __init__(self, home: Path, mode: str, fast: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.values: dict[str, float] = {}
        self.down = False
        self.home = home
        self.check = intent.Check(
            SLUG,
            mode,
            NOW,
            Ledger(),
            Mail(),
            lambda url: {**PR, "head": "head"},
            self.ask,
            home=home,
            head=(lambda url: "head") if fast else None,
            text=(lambda url: intent.text_key(PR["title"], PR["body"])) if fast else None,
        )

    def decide(self, state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        self.calls.append(state)
        if self.down:
            raise ClassifierUnavailable("down")
        ruled = RULING in state.get("scope_rulings", []) and "scope_rulings" in questions["aligned"].instructions
        values = {"usable": 0.9 if ruled else 0.1, "aligned": 0.9 if ruled else 0.1, "weakens": 0.1, **self.values}
        return DecisionResult({key: Answer("noul", noul=values.get(key, 0.9)) for key in questions}, "test")

    def ask(self, state: dict[str, Any]) -> dict[str, Any]:
        return intent.judged(state, decide=self.decide)

    def run(self, *comments: dict[str, Any], now: int = NOW) -> dict[str, Any]:
        replace(self.check, now_ms=now).run(document(*comments))
        record = Verdicts(SLUG, "intent", self.home).read(TASK)
        assert record is not None
        return record


@pytest.mark.parametrize("mode,fast", [("observe", False), ("enforce", False), ("coach", False), ("coach", True)])
@pytest.mark.parametrize(
    "by", ["operator", "master@demo", "master-2@a1b2c3-0003", "slave@a1b2c3-0002", "slave-2@a1b2c3-0002"]
)
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_a_new_authorized_ruling_rejudges_the_failed_pull(tmp_path: Path, mode: str, fast: bool, by: str) -> None:
    pull = PullRuling(tmp_path, mode, fast)
    assert pull.run()["verdict"] == "fail"
    record = pull.run(ruling(by), now=NOW + 10)
    assert record["verdict"] == "pass"
    assert len(pull.calls) == 2
    assert pull.calls[-1]["scope_rulings"] == [RULING]
    assert record["ruled"] == NOW + 5
    stored = intent.pull_verdict(SLUG, TASK, URL, tmp_path)
    assert stored is not None and stored["ruled"] == NOW + 5
    assert pull.run(ruling(by), now=NOW + 20)["verdict"] == "pass"
    assert len(pull.calls) == 2


@pytest.mark.parametrize("mode,fast", [("enforce", False), ("coach", False), ("coach", True)])
@pytest.mark.parametrize("values", [{"usable": 0.1, "delivers": 0.1}, {"weakens": 0.9}])
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_a_scope_ruling_leaves_missing_work_and_weakened_gates_refused(
    tmp_path: Path, mode: str, fast: bool, values: dict[str, float]
) -> None:
    pull = PullRuling(tmp_path, mode, fast)
    pull.values = values
    assert pull.run()["verdict"] == "fail"
    assert pull.run(ruling(), now=NOW + 10)["verdict"] == "fail"
    assert pull.run(ruling(), now=NOW + 20)["verdict"] == "fail"


@pytest.mark.parametrize("mode,fast", [("enforce", False), ("coach", False), ("coach", True)])
@pytest.mark.parametrize(
    "comment",
    [ruling(ME), ruling(at=NOW - 5), ruling(text="Looks good"), ruling(deleted=True)],
)
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_an_engineer_stale_or_unrelated_comment_clears_nothing(
    tmp_path: Path, mode: str, fast: bool, comment: dict[str, Any]
) -> None:
    pull = PullRuling(tmp_path, mode, fast)
    assert pull.run()["verdict"] == "fail"
    assert pull.run(comment, now=NOW + 10)["verdict"] == "fail"
    assert len(pull.calls) == 1


@pytest.mark.parametrize("fast", [False, True])
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_a_failed_ruling_is_judged_once_and_again_after_its_amendment(tmp_path: Path, fast: bool) -> None:
    pull = PullRuling(tmp_path, "coach", fast)
    assert pull.run()["verdict"] == "fail"
    comment = ruling(text="In scope: Some other work.")
    assert pull.run(comment, now=NOW + 10)["verdict"] == "fail"
    assert len(pull.calls) == 2
    assert pull.run(comment, now=NOW + 20)["verdict"] == "fail"
    assert len(pull.calls) == 2
    amended = {**comment, "text": RULING, "edited_at": NOW + 25}
    assert pull.run(amended, now=NOW + 30)["verdict"] == "pass"
    assert len(pull.calls) == 3


@pytest.mark.parametrize("mode,fast", [("enforce", False), ("coach", False), ("coach", True)])
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_an_unanswered_ruling_keeps_the_failure_until_a_judge_answers(tmp_path: Path, mode: str, fast: bool) -> None:
    pull = PullRuling(tmp_path, mode, fast)
    assert pull.run()["verdict"] == "fail"
    pull.down = True
    assert pull.run(ruling(), now=NOW + 10)["verdict"] == "fail"
    pull.down = False
    assert pull.run(ruling(), now=NOW + 20)["verdict"] == "pass"
    assert len(pull.calls) == 3


@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_a_ruling_does_not_invalidate_a_stored_pass(tmp_path: Path) -> None:
    pull = PullRuling(tmp_path, "coach", True)
    pull.values = {"usable": 0.9}
    assert pull.run()["verdict"] == "pass"
    assert pull.run(ruling(), now=NOW + 10)["verdict"] == "pass"
    assert len(pull.calls) == 1


@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_only_pull_scope_questions_read_the_ruling() -> None:
    state = {"plan_lines": "1-1", "plan_chunk": "Deliver the gate"}
    questions = intent.questions_for(state)
    assert [key for key, question in questions.items() if "scope_rulings" in question.instructions] == [
        "aligned",
        "overdelivers",
    ]


@pytest.mark.parametrize("mode,fast", [("enforce", False), ("coach", False), ("coach", True)])
@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_a_failed_pull_stays_refused_through_ruling_refresh_outages(
    tmp_path: Path, mode: str, fast: bool, raises: bool
) -> None:
    pull = PullRuling(tmp_path, mode, fast)
    assert pull.run()["verdict"] == "fail"
    original = pull.check

    def unavailable(url: str) -> None:
        if raises:
            raise RuntimeError("pull view unavailable")

    pull.check = replace(original, view=unavailable)
    assert pull.run(ruling(), now=NOW + 10)["verdict"] == "fail"
    stored = intent.pull_verdict(SLUG, TASK, URL, tmp_path)
    assert stored is not None and stored["verdict"] == "fail" and stored["head"] == "head"
    pull.check, pull.down = original, True
    assert pull.run(ruling(), now=NOW + 20)["verdict"] == "fail"
    stored = intent.pull_verdict(SLUG, TASK, URL, tmp_path)
    assert stored is not None and stored["verdict"] == "fail"
    pull.down = False
    assert pull.run(ruling(), now=NOW + 30)["verdict"] == "pass"


@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_an_inflight_pull_judgment_is_replaced_after_a_newer_ruling(tmp_path: Path) -> None:
    pull = PullRuling(tmp_path, "enforce")
    assert pull.run()["verdict"] == "fail"
    started, release = Event(), Event()
    judging = intent.Judging(workers=1)

    def ask(state: dict[str, Any]) -> dict[str, Any]:
        if RULING not in state["scope_rulings"]:
            started.set()
            assert release.wait(10)
        return pull.ask(state)

    check = replace(pull.check, judging=judging, ask=ask, now_ms=NOW + 10)
    try:
        check.run(document(ruling(text="In scope: Some other work.")))
        assert started.wait(10)
        check = replace(check, now_ms=NOW + 20)
        check.run(document(ruling(at=NOW + 15)))
    finally:
        release.set()
        judging.pool.shutdown(wait=True)
    replace(check, now_ms=NOW + 30).run(document(ruling(at=NOW + 15)))
    record = Verdicts(SLUG, "intent", tmp_path).read(TASK)
    assert record is not None and record["verdict"] == "pass" and record["ruled"] == NOW + 15
