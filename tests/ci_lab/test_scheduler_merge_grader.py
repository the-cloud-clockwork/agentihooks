import json
from pathlib import Path

import pytest

from scripts.ci_lab import scheduler, static_exclusions
from scripts.ci_lab.digests import StaticInputs, Toolchain, static_key
from scripts.ci_lab.scheduler import GradeRequest
from scripts.ci_lab.static_gates import StaticGate
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_scheduler import ACTOR, LOCK, _blob, _git
from tests.ci_lab.test_scheduler import origin as origin
from tests.ci_lab.test_scheduler_merge_base import _expander, _moved, _tree
from tests.ci_lab.test_scheduler_merge_resolution import _synthetic_merge

JOBS = ("lint", "type-gate", "test-count")
WORKFLOW = "jobs: {protected: {}}\n"
REGISTRY = {"gates": {"protected": {}}}


@pytest.mark.feature("lab-protected-grader-follows-merge-parent")
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST])
def test_resolved_merge_uses_its_parent_for_every_protected_static_grader_read(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, tier: Priority
) -> None:
    repo, event_base, head = origin
    delivery = json.loads(_git(repo, "show", f"{event_base}:delivery.yaml"))
    delivery["lab"]["authoritative"] = list(JOBS)
    parent = _moved(
        repo,
        event_base,
        {
            ".github/workflows/test.yml": WORKFLOW,
            ".github/input-keys.json": json.dumps(REGISTRY),
            ".github/workflows/scan.yaml": "jobs: {current: {}}\n",
            "delivery.yaml": json.dumps(delivery),
        },
    )
    merge = _synthetic_merge(repo, parent, head, monkeypatch)
    expander = _expander(tmp_path, monkeypatch)
    seen: list[tuple[str, object, object]] = []

    def discover(workflow: str, registry: object, reusable: object) -> list[StaticGate]:
        seen.append((workflow, registry, reusable))
        return [StaticGate(f"{job}/check", job, "check", (), (), "", ("src/a.py",), ("src/a.py",)) for job in JOBS]

    monkeypatch.setattr(scheduler, "discover", discover)
    found = expander.expand(GradeRequest(f"file://{repo}", head, event_base, tier, ACTOR, False, graded_commit=merge))
    assert found.grader == parent
    assert found.merge_base == parent
    assert found.graded_commit == merge
    assert found.tree == _tree(repo, merge)
    assert found.authoritative == frozenset(JOBS)
    [(workflow, registry, reusable)] = seen
    assert workflow == WORKFLOW
    assert registry == REGISTRY
    assert isinstance(reusable, dict)
    assert reusable["scan.yaml"] == {"jobs": {"current": {}}}
    chain = Toolchain("3.12", {}, _blob(repo, merge, LOCK), _blob(repo, merge, "pyproject.toml"), "image", {})
    for job in JOBS:
        [unit] = found.gates[job]
        expected = StaticInputs(
            f"{job}/check",
            {"src/a.py": _blob(repo, merge, "src/a.py")},
            {"src/a.py": _blob(repo, parent, "src/a.py")},
            _tree(repo, parent),
            chain,
        )
        assert unit.key == static_key(expected)
        assert unit.members == (f"{job}/check",)


@pytest.mark.feature("lab-protected-grader-follows-merge-parent")
def test_resolved_merge_obeys_an_exclusion_added_only_to_its_protected_parent(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, event_base, head = origin
    parent = _moved(
        repo,
        event_base,
        {
            static_exclusions.PATH: json.dumps({"size": {"needs": ["network"], "reason": "network unavailable"}}),
        },
    )
    merge = _synthetic_merge(repo, parent, head, monkeypatch)
    found = _expander(tmp_path, monkeypatch).expand(
        GradeRequest(f"file://{repo}", head, event_base, Priority.PULL_REQUEST, ACTOR, False, graded_commit=merge)
    )
    assert found.gates["lint"] == ()
