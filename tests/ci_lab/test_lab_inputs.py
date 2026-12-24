from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.checks import Output
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import HeadEvent
from tests.ci_lab.test_scheduler import ACTOR, Expander, Inbox, Lab, Run, _commit, _drop, fake_redis
from tests.ci_lab.test_scheduler import origin as origin
from tests.ci_lab.test_scheduler_merge_base import _expander
from tests.ci_lab.test_scheduler_merge_resolution import _synthetic_merge

WORKFLOW = ".github/workflows/test.yml"
REGISTRY = ".github/input-keys.json"
DELIVERY = "delivery.yaml"
Origin = tuple[Path, str, str]


def _lacking(repo: Path, *paths: str) -> tuple[str, str]:
    kept = {path: (repo / path).read_text() for path in paths}
    return _drop(repo, *paths), _commit(repo, kept)


def _refusal(expander: scheduler.MirrorExpander, request: GradeRequest) -> str:
    with pytest.raises(ValueError, match="lacks lab inputs") as refused:
        expander.expand(request)
    assert refused.type.__name__ == "MissingLabInputs"
    return str(refused.value)


@pytest.mark.feature("lab-missing-inputs-named-refusal")
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST, Priority.QUEUE])
@pytest.mark.parametrize("paths", [(WORKFLOW,), (REGISTRY,), (DELIVERY,), (WORKFLOW, REGISTRY, DELIVERY)])
def test_a_base_without_lab_inputs_is_refused_naming_each_missing_path_even_when_the_head_carries_them(
    tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch, tier: Priority, paths: tuple[str, ...]
) -> None:
    repo, _, _ = origin
    base, head = _lacking(repo, *paths)
    remote = f"file://{repo}"
    refusal = _refusal(_expander(tmp_path, monkeypatch), GradeRequest(remote, head, base, tier, ACTOR, False))
    assert refusal == f"{remote} lacks lab inputs at {base}: {', '.join(paths)}"


@pytest.mark.feature("lab-missing-inputs-named-refusal")
@pytest.mark.parametrize("paths", [(WORKFLOW,), (REGISTRY,), (WORKFLOW, REGISTRY)])
def test_a_promotion_head_without_lab_inputs_is_refused_at_the_head(
    tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch, paths: tuple[str, ...]
) -> None:
    repo, base, _ = origin
    head = _drop(repo, *paths)
    remote = f"file://{repo}"
    request = GradeRequest(remote, head, base, Priority.PROMOTION, ACTOR, False)
    refusal = _refusal(_expander(tmp_path, monkeypatch), request)
    assert refusal == f"{remote} lacks lab inputs at {head}: {', '.join(paths)}"


@pytest.mark.feature("lab-missing-inputs-named-refusal")
def test_a_promotion_head_needs_its_delivery_declaration_only_when_it_names_a_promotion(
    tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, _ = origin
    head = _drop(repo, DELIVERY)
    remote = f"file://{repo}"
    request = GradeRequest(remote, head, base, Priority.PROMOTION, ACTOR, False)
    expander = _expander(tmp_path, monkeypatch)
    assert expander.expand(request).grader == head
    refusal = _refusal(expander, replace(request, promotion=head))
    assert refusal == f"{remote} lacks lab inputs at {head}: {DELIVERY}"


@pytest.mark.feature("lab-missing-inputs-named-refusal")
def test_a_test_merge_is_refused_at_its_first_parent_when_only_the_delivered_base_carries_the_inputs(
    tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, _ = origin
    parent, head = _lacking(repo, REGISTRY)
    merge = _synthetic_merge(repo, parent, head, monkeypatch)
    remote = f"file://{repo}"
    request = GradeRequest(remote, head, base, Priority.PULL_REQUEST, ACTOR, False, graded_commit=merge)
    refusal = _refusal(_expander(tmp_path, monkeypatch), request)
    assert refusal == f"{remote} lacks lab inputs at {parent}: {REGISTRY}"


@pytest.mark.feature("lab-missing-inputs-named-refusal")
def test_the_release_pass_logs_the_refusal_and_posts_it_on_the_failed_required_check(
    tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _, _ = origin
    base, head = _lacking(repo, WORKFLOW, REGISTRY, DELIVERY)
    remote = f"file://{repo}"
    state = Lab(fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander({}))
    ports = scheduler.Ports(state.inbox, _expander(tmp_path, monkeypatch), state.checks, state.hotfixes, state.kube)
    settings = scheduler.Settings(frozenset({ACTOR}), 0, Policy())
    run = Run(state, scheduler.Scheduler(state.client, state.objects, ports, settings))
    event = HeadEvent("pull_request", remote, head, base, ACTOR, "synchronize")
    state.inbox.pending.append(scheduler.Head(event, "pr-42", ""))
    refusal = f"{remote} lacks lab inputs at {base}: {WORKFLOW}, {REGISTRY}, {DELIVERY}"
    [action] = [line for line in run.tick(1000) if line.startswith("cannot expand")]
    assert action == f"cannot expand {head}: {refusal}"
    reason = f"cannot expand {head} against {base}: {refusal}"
    commit = f"{remote}/commit/{head}"
    output = Output("pull_request grade cannot expand", reason, (), "unexpanded-1000", "unknown", commit)
    assert state.poster.posts == [(head, scheduler.REQUIRED, "completed", "failure", output, True)]
    assert "exit status" not in action + reason
    assert state.client.hgetall(scheduler.WAITING) == {}
    assert run.grades() == []
