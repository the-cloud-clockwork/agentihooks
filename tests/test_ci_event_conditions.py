"""No job or step of a workflow waits for an event that never starts the workflow."""

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_wiring

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]
_EVENT = re.compile(r"github\.event_name\s*==\s*'(\w+)'")
_STRING = re.compile(r"'[^']*'")
_SIGNS = re.compile(r"[()&|]")
_LEFT = {
    "test.yml/select/Look up the base revision's dev durations",
    "test.yml/unit/Record this leg's passed tests",
    "test.yml/unit/Upload this leg's branch coverage",
    "test.yml/unit/Upload this leg's branch record",
    "test.yml/unit-rerun/Record this leg's passed tests",
    "test.yml/unit-rerun/Upload this leg's branch coverage",
    "test.yml/unit-rerun/Upload this leg's branch record",
    "test.yml/unit-selected",
    "test.yml/sonar-prepare",
    "test.yml/sonar/Require prepared pull request coverage",
    "test.yml/sonar/Download prepared pull request coverage",
    "test.yml/sonar/Verify prepared pull request coverage",
    "test.yml/sonar-after-unit/Require prepared pull request coverage",
    "test.yml/sonar-after-unit/Download prepared pull request coverage",
    "test.yml/sonar-after-unit/Verify prepared pull request coverage",
    "test.yml/mutation-plan/Check out the protected grader",
    "test.yml/mutation-plan/Upload the mutation-plan step peak memory",
    "test.yml/mutation-shard/Mutate changed Python files",
    "proofs.yml/mutation-plan/Check out the protected grader",
    "proofs.yml/mutation-plan/Upload the mutation-plan step peak memory",
    "proofs.yml/mutation-shard/Mutate changed Python files",
    "writer-lock.yml/events",
    "writer-lock.yml/features",
    "writer-lock.yml/hive-join",
    "writer-lock.yml/tick",
    "writer-lock.yml/inputs/Select events launch smoke inputs",
    "writer-lock.yml/inputs/Select feature suite inputs",
    "writer-lock.yml/inputs/Select hive join smoke inputs",
    "writer-lock.yml/inputs/Select lab sandbox inputs",
    "writer-lock.yml/inputs/Select tick guard inputs",
}


def _split(expression: str, operator: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for index, sign in enumerate(expression):
        depth += (sign == "(") - (sign == ")")
        if depth == 0 and expression.startswith(operator, index):
            parts.append(expression[start:index])
            start = index + len(operator)
    return [part.strip() for part in [*parts, expression[start:]]]


def _never(expression: str, starts: set[str]) -> bool:
    for operator, joined in (("||", all), ("&&", any)):
        parts = _split(expression, operator)
        if len(parts) > 1:
            return joined(_never(part, starts) for part in parts)
    if expression.startswith("(") and expression.endswith(")"):
        return _never(expression[1:-1].strip(), starts)
    asked = _EVENT.fullmatch(expression)
    return asked is not None and asked.group(1) not in starts


def _waits(body: Mapping[str, Any], starts: set[str]) -> bool:
    condition = str(body.get("if", "")).strip()
    wrapped = re.fullmatch(r"\$\{\{(.*)\}\}", condition, re.DOTALL)
    expression = wrapped.group(1).strip() if wrapped else condition
    return _never(_STRING.sub(lambda text: _SIGNS.sub("", text.group()), expression), starts)


def _starts(name: str, workflows: Mapping[str, dict[Any, Any]], seen: frozenset[str] = frozenset()) -> set[str]:
    events = set(ci_wiring.triggers(workflows[name]))
    if "workflow_call" in events:
        events.remove("workflow_call")
        for caller, workflow in workflows.items():
            used = [str(job.get("uses", "")).partition("@")[0] for job in (workflow.get("jobs") or {}).values()]
            if caller not in seen and any(path.endswith(f".github/workflows/{name}") for path in used):
                events |= _starts(caller, workflows, seen | {name})
    return events


def _idle(workflows: Mapping[str, dict[Any, Any]]) -> Iterator[str]:
    for name, workflow in workflows.items():
        starts = _starts(name, workflows)
        for job, body in (workflow.get("jobs") or {}).items():
            if _waits(body, starts):
                yield f"{name}/{job}"
                continue
            for step in body.get("steps") or []:
                if _waits(step, starts):
                    yield f"{name}/{job}/{step.get('name') or step.get('uses')}"


@pytest.mark.feature("workflow-steps-have-a-starting-event")
def test_no_job_or_step_waits_for_an_event_that_never_starts_its_workflow() -> None:
    assert set(_idle(ci_wiring.load(_ROOT))) == _LEFT


@pytest.mark.feature("workflow-steps-have-a-starting-event")
@pytest.mark.parametrize(
    ("condition", "idle"),
    [
        ("github.event_name == 'pull_request'", True),
        ("${{ always() && github.event_name == 'pull_request' }}", True),
        ("(github.event_name == 'pull_request' || github.event_name == 'merge_group') && inputs.base", True),
        ("github.event_name == 'pull_request' || github.event_name == 'push'", False),
        ("github.event_name != 'pull_request'", False),
        ("steps.one.outcome == 'failure'", False),
        ("contains(inputs.base, ')') && github.event_name == 'pull_request'", True),
        ("", False),
    ],
)
@pytest.mark.parametrize("prefix", ["./", "the-cloud-clockwork/agentihooks/"])
def test_a_planted_condition_is_named_only_when_no_event_meets_it(prefix: str, condition: str, idle: bool) -> None:
    called = {"on": {"workflow_call": None}, "jobs": {"check": {"steps": [{"name": "Planted", "if": condition}]}}}
    caller = {"on": {"push": None}, "jobs": {"call": {"uses": f"{prefix}.github/workflows/called.yml@dev"}}}
    assert list(_idle({"called.yml": called, "caller.yml": caller})) == (["called.yml/check/Planted"] if idle else [])
