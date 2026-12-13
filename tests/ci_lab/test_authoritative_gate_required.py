"""The lab posts the required check of a pull request grade as `Gate — Required` only when the grader's delivery.yaml
sets lab.gate_required; every other grade keeps its lab names."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests

from scripts.ci_lab import checks, scheduler
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_authoritative_checks import graded
from tests.ci_lab.test_scheduler import (
    CHECK_RUNS,
    DELIVERY,
    HEAD_A,
    SLUG,
    SUITE_MANIFEST,
    FixtureToken,
    Port,
    Run,
    _commit,
    _suite,
    github,
    plan,
    restarted,
    unit,
)
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import origin as origin
from tests.ci_lab.test_scheduler import staticless as staticless

FLAGGED = {**DELIVERY["lab"], "gate_required": True}
GATED = json.dumps({"lab": FLAGGED})


@pytest.mark.feature("lab-posts-gate-required")
def test_a_pull_request_grade_whose_base_sets_the_flag_posts_its_required_check_as_gate_required(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _, _ = origin
    gated = _commit(repo, {"delivery.yaml": GATED})
    head = _commit(repo, {"src/a.py": "a = 3\n", "docs/c.md": "d\n"})
    names = graded(tmp_path, monkeypatch, repo, [("pull_request", head, gated)])
    assert names == {head: ["lab-shadow/lint", "lab-shadow/docs", "Gate — Required"]}


@pytest.mark.feature("lab-posts-gate-required")
def test_a_head_setting_the_flag_itself_and_a_dev_push_grade_keep_the_shadow_required_name(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, _ = origin
    head = _commit(repo, {"delivery.yaml": GATED, "src/a.py": "a = 3\n", "docs/c.md": "d\n"})
    names = graded(tmp_path, monkeypatch, repo, [("pull_request", head, base), ("push", head, base)])
    assert names == {head: ["lab-shadow/lint", "lab-shadow/docs", "lab-shadow/required"] * 2}


@pytest.mark.feature("lab-posts-gate-required")
def test_only_a_hotfix_or_pull_request_grade_that_is_no_plant_posts_the_gate_and_only_when_asked() -> None:
    for tier in (Priority.HOTFIX, Priority.PULL_REQUEST):
        assert scheduler.posts_gate_required(FLAGGED, tier, False)
        assert not scheduler.posts_gate_required(FLAGGED, tier, True)
        assert not scheduler.posts_gate_required(DELIVERY["lab"], tier, False)
        assert not scheduler.posts_gate_required({**FLAGGED, "gate_required": False}, tier, False)
    for tier in (Priority.QUEUE, Priority.PROMOTION, Priority.BACKFILL):
        assert not scheduler.posts_gate_required(FLAGGED, tier, False)


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.usefixtures("staticless")
def test_the_plan_of_a_pull_request_or_hotfix_grade_carries_the_flag_and_a_merge_group_plan_never_does(
    tmp_path: Path,
) -> None:
    suite = _suite(tmp_path, FLAGGED)
    expander = Port(SUITE_MANIFEST).expander(tmp_path)
    assert expander.expand(suite.request(Priority.PULL_REQUEST)).gate_required
    assert expander.expand(suite.request(Priority.HOTFIX)).gate_required
    assert not expander.expand(suite.request(Priority.QUEUE)).gate_required


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.usefixtures("staticless")
def test_a_base_without_the_flag_plans_no_gate(tmp_path: Path) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    assert not Port(SUITE_MANIFEST).expander(tmp_path).expand(suite.request(Priority.PULL_REQUEST)).gate_required


@pytest.mark.feature("lab-posts-gate-required")
def test_a_restarted_scheduler_advances_the_gate_required_check_run_it_opened(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []
    seeds: list[tuple[Any, ...]] = []
    seed = checks.Checks.seed

    def spy(self: checks.Checks, *args: Any) -> None:
        seeds.append(args)
        seed(self, *args)

    monkeypatch.setattr(requests, "request", github(calls))
    monkeypatch.setattr(checks.Checks, "seed", spy)
    gated = replace(plan({"lint": (unit(1),)}), gate_required=True)
    first = restarted(lab({HEAD_A: gated}), checks.Checks(SLUG, FixtureToken()))
    first.push(HEAD_A, event="pull_request", action="synchronize")
    first.tick(1000)
    grade = first.grade(HEAD_A)
    again = restarted(first, checks.Checks(SLUG, FixtureToken()))
    again.lease()
    again.tick(1100)
    assert grade.gate_required
    assert calls == [
        ("POST", CHECK_RUNS),
        ("POST", CHECK_RUNS),
        ("PATCH", f"{CHECK_RUNS}/1"),
        ("PATCH", f"{CHECK_RUNS}/2"),
    ]
    assert seeds == [
        (HEAD_A, "lint", grade.run, 1, "queued", True),
        (HEAD_A, checks.GATE_REQUIRED, grade.run, 2, "queued", True),
    ]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_grade_state_stored_before_the_flag_was_kept_loads_without_it(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    key = scheduler.GRADES + run.grade(HEAD_A).run
    stored = scheduler.grade_document(run.lab.client.hgetall(key))
    stored.pop("gate_required", None)
    run.lab.client.set(key, json.dumps(stored))
    run.lease()
    run.tick(1100)
    assert run.grade(HEAD_A).gate_required is False
    assert [shadow for *_, shadow in run.lab.poster.posts] == [True, True, True, True]
