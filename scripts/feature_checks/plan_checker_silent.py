from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from hooks.classifier import Answer, ClassifierUnavailable, DecisionResult
from hooks.classifier.questions import Question
from scripts.gates import Who, build
from scripts.swarm import naming, prompt, trace_plan


def _retry(probability: float) -> bool:
    who = Who(name=naming.build("engineer", "a1b2c3", 1), swarm="probe", task="probe")
    state = {"task": "Retry a missing plan verdict"}
    calls = [0]

    def decide(state: dict[str, Any], questions: dict[str, Question], **kwargs: object) -> DecisionResult:
        calls[0] += 1
        if calls[0] < 3:
            raise ClassifierUnavailable("timeout")
        answers = {
            name: Answer(type="score", score=1.0, confidence=0.9)
            if question.type == "score"
            else Answer(type="noul", noul=probability)
            for name, question in questions.items()
        }
        return DecisionResult(answers, "probe")

    with TemporaryDirectory() as directory, patch.object(trace_plan, "decide", decide):
        folder = Path(directory)
        (folder / trace_plan.PLAN).write_text("- retry the plan | source | the task needs a verdict\n")
        for at in (1, 2):
            record, blocked = trace_plan.run(folder, state, object(), who, "enforce", home=folder, now_ms=at)
            if record["verdict"] != trace_plan.UNCHECKED or blocked or record["at"] != at:
                return False
            if build.plan_areas(folder, who, (), state) != (trace_plan.UNCHECKED, []):
                return False
        record, blocked = trace_plan.run(folder, state, object(), who, "enforce", home=folder, now_ms=3)
        expected = trace_plan.PASS if isclose(probability, 0.9) else trace_plan.FAIL
        return (
            calls[0] == 3
            and record["verdict"] == expected
            and not blocked
            and build.plan_areas(folder, who, (), state)[0] == expected
        )


def holds() -> bool:
    launch = " ".join(prompt.RECON_FIRST)
    record = {"verdict": trace_plan.UNCHECKED, "pieces": [], "reasons": [trace_plan.NO_ANSWER]}
    report = trace_plan.report("probe", record, False)["next"]
    words = ("unchecked is no verdict", "edits are allowed and counted", "run trace-plan again before landing")
    return (
        all(word in launch and word in report for word in words)
        and "A refusing verdict stops an edit or commit" in launch
        and "before a passing verdict" not in launch
        and _retry(0.9)
        and _retry(0.1)
    )
