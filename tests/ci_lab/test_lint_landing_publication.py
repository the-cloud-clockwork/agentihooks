import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import lint_landing, outcomes, scheduler
from scripts.ci_lab.grade_state import Flags, Slot, State
from scripts.ci_lab.retry import Policy
from scripts.swarm.store import SwarmError
from tests.ci_lab.test_scheduler import HEAD_A, Run, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab

HEAD = "a" * 40
BASE = "b" * 40
REPO = "github.com/example/repo"
BRANCH = "engineer-323133-32411"


def grade(outcomes: dict[str, int] | None = None, conclusion: str = "failure") -> dict[str, Any]:
    lint: dict[str, Any] = {"status": "completed", "conclusion": conclusion}
    if outcomes is not None:
        lint["outcomes"] = outcomes
    return {"repo": REPO, "head": HEAD, "base": BASE, "grader": BASE, "checks": {"lint": lint}}


@contextmanager
def landing(grades: list[dict[str, Any]], refs: list[str] | None = None) -> Iterator[None]:
    def git(root: Path, *args: str) -> str:
        if args == ("rev-parse", "HEAD"):
            return HEAD
        if args == ("remote", "get-url", "origin"):
            return f"https://{REPO}.git"
        if args == ("symbolic-ref", "--quiet", "--short", "HEAD"):
            return BRANCH
        if args[0] == "ls-remote":
            return "\n".join(f"{HEAD}\t{ref}" for ref in refs or []) if "lab" in args else ""
        return "promotion"

    with (
        patch.object(lint_landing, "promoted", return_value=BASE),
        patch.object(lint_landing, "changed", return_value=["scripts/rule.py"]),
        patch.object(lint_landing.publish, "git", side_effect=git),
        patch.object(lint_landing.publish, "lab_grades", return_value=grades),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
    ):
        yield


@pytest.mark.feature("lab-lint-rule-landing")
def test_real_red_and_missing_grade_still_refuse_before_any_development_push(tmp_path: Path) -> None:
    for grades, message in (([grade()], "protected lab lint refuses"), ([], "pending")):
        with landing(grades), patch.object(lint_landing, "request"), pytest.raises(SwarmError, match=message):
            lint_landing.check(tmp_path, "probe")


@pytest.mark.feature("lab-lint-rule-landing")
def test_exact_head_is_on_a_numbered_origin_branch_before_the_lab_request(tmp_path: Path) -> None:
    def git(root: Path, *args: str) -> str:
        if args == ("symbolic-ref", "--quiet", "--short", "HEAD"):
            return BRANCH
        return f"{'c' * 40}\trefs/heads/{BRANCH}-1\n" if "origin" in args else ""

    with (
        patch.object(lint_landing.checkout, "carry", return_value=True),
        patch.object(lint_landing.publish, "git", side_effect=git),
        patch.object(lint_landing.git_https, "run", return_value=subprocess.CompletedProcess([], 0)) as pushed,
    ):
        lint_landing.request(tmp_path, HEAD, BASE)
    commands = [call.args[0] for call in pushed.call_args_list]
    assert commands[0] == ["git", "push", "origin", f"{HEAD}:refs/heads/{BRANCH}-2"]
    assert commands[1][-2:] == ["lab", f"{HEAD}:refs/grade/lint-landing/{BASE}/{HEAD}"]
    assert all("--force" not in command and not any(arg.endswith(":dev") for arg in command) for command in commands)


@pytest.mark.feature("lab-lint-rule-landing")
def test_origin_publication_failure_never_requests_a_lab_grade(tmp_path: Path) -> None:
    with (
        patch.object(lint_landing.checkout, "carry", return_value=True),
        patch.object(lint_landing.publish, "git", return_value=BRANCH),
        patch.object(lint_landing.git_https, "run", return_value=subprocess.CompletedProcess([], 1)) as pushed,
        pytest.raises(SwarmError, match="GitHub"),
    ):
        lint_landing.request(tmp_path, HEAD, BASE)
    assert pushed.call_count == 1
    assert "origin" in pushed.call_args.args[0]


@pytest.mark.feature("lab-lint-rule-landing")
@pytest.mark.parametrize("outcomes", [{"passed": 26, "unserved": 18}, {"unserved": 1}])
def test_only_unserved_lint_failure_is_pending_and_a_later_green_counts(outcomes: dict[str, int]) -> None:
    unserved = grade(outcomes)
    assert lint_landing.verdict([unserved], REPO, HEAD, BASE) == "pending"
    assert lint_landing.verdict([unserved, grade(conclusion="success")], REPO, HEAD, BASE) == "success"


@pytest.mark.feature("lab-lint-rule-landing")
@pytest.mark.parametrize("outcomes", [None, {}, {"unserved": 1, "failed": 1}, {"unserved": 1, "": 1}, {"unserved": -1}])
def test_true_red_or_unproven_outcomes_keep_refusing(outcomes: dict[str, int] | None) -> None:
    assert lint_landing.verdict([grade(outcomes), grade(conclusion="success")], REPO, HEAD, BASE) == "failure"


@pytest.mark.feature("lab-lint-rule-landing")
def test_unserved_grade_is_requested_twice_then_refused_by_name(tmp_path: Path) -> None:
    refs: list[str] = []

    def push(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "lab" in command:
            refs.append(command[-1].split(":", 1)[1])
        return subprocess.CompletedProcess(command, 0)

    with (
        landing([grade({"passed": 26, "unserved": 18})], refs),
        patch.object(lint_landing.checkout, "carry", return_value=True),
        patch.object(lint_landing.git_https, "run", side_effect=push),
    ):
        for attempt in (1, 2):
            with pytest.raises(SwarmError, match="pending.*unserved"):
                lint_landing.check(tmp_path, "probe")
            assert refs[-1] == f"refs/grade/lint-landing/{BASE}/{HEAD}-retry-{attempt}"
        with pytest.raises(SwarmError, match="unserved.*twice"):
            lint_landing.check(tmp_path, "probe")
    assert len(refs) == 2


@pytest.mark.feature("lab-lint-rule-landing")
def test_scheduler_summary_carries_only_the_lint_units_outcomes() -> None:
    state = State("run", REPO, HEAD, BASE, 2, "lane", HEAD, BASE, Flags(), {}, [])
    state.units = {
        "ok": Slot("static", "ok", [], outcome="passed"),
        "lost": Slot("static", "lost", [], outcome="unserved"),
        "bad-test": Slot("test", "bad-test", [], outcome="failed"),
    }
    state.gates = {"lint": ["ok", "lost"], "tests": ["bad-test"]}
    state.posted = {"lint": ["completed", "failure"]}
    shown = scheduler.summary(state)
    assert shown["checks"]["lint"]["outcomes"] == {"passed": 1, "unserved": 1}
    assert lint_landing.verdict([shown], REPO, HEAD, BASE) == "pending"


@pytest.mark.feature("lab-lint-rule-landing")
def test_a_numbered_lint_request_actually_regrades_unserved_units(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = lab({HEAD_A: pull_plan({"lint": (item,)})}, retries=Policy(lost=0))
    run.push(HEAD_A, lane="engineer-1", event="notice", ref="refs/grade/lint-landing/base/head")
    run.tick(1000)
    [grant] = run.lease()
    run.finish(grant, outcomes.UNSERVED)
    run.tick(1100)
    first = run.grade(HEAD_A)
    assert first.posted["lint"] == ["completed", "failure"]
    assert run.store.get(item.kind, item.key) is None
    retry_ref = "refs/grade/lint-landing/base/head-retry-1"
    run.push(HEAD_A, lane="engineer-1", event="notice", ref=retry_ref)
    run.tick(2000)
    again = run.engine.grade(f"{first.run}-2000")
    assert again is not None
    assert again.ref == retry_ref
    [retry] = run.lease()
    run.finish(retry, outcomes.PASSED, {"seconds": 1.0})
    run.tick(2100)
    completed = run.engine.grade(again.run)
    assert completed is not None
    assert completed.posted["lint"] == ["completed", "success"]


@pytest.mark.feature("lab-lint-rule-landing")
def test_registered_fresh_check_detects_missing_publication_and_unserved_regression() -> None:
    from scripts.feature_checks import landing_publication
    from scripts.feature_checks.registered import landing_publication as registered

    assert registered.check is landing_publication.observes
    assert registered.check()
    with patch.object(lint_landing, "_publish_head"):
        assert not registered.check()
    with patch.object(lint_landing, "_unserved", return_value=False):
        assert not registered.check()
