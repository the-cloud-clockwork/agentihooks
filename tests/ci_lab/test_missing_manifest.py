import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from scripts.ci_lab import executors, outcomes, scheduler, worker
from scripts.ci_lab.objects import unit_path
from scripts.ci_lab.units import Unit
from tests.ci_lab import test_executors as support
from tests.ci_lab.test_manifest_identity import batch
from tests.ci_lab.test_scheduler import BASE, HEAD_A, TREE, Run, key
from tests.ci_lab.test_scheduler import lab as lab


def _unit() -> Unit:
    original = batch(False)
    return replace(original, manifest_digest=hashlib.sha256(original.manifest.encode()).hexdigest())


@pytest.mark.feature("lab-missing-manifest-fails")
def test_a_lease_without_its_stored_manifest_ends_missing_manifest_before_any_test_resource(tmp_path: Path) -> None:
    unit = replace(_unit(), manifest="")
    lease = worker.Lease("job", "token", HEAD_A, unit, 1, 1500, BASE, BASE)
    pod = support.pod_of(tmp_path, support.FakeWorktrees({}))
    suite = executors.Suite(tmp_path / "absent", tmp_path / "flakes")
    finished = executors.tests(pod, suite, lease, pod.runs)
    assert finished.outcome == outcomes.MISSING_MANIFEST
    report = json.loads(finished.report.read_text())
    assert report["missing_manifest"] == unit.key
    assert f"{unit.key}: missing manifest" in finished.log.read_text()
    assert cast(support.FakeWorktrees, pod.trees.worktrees).calls == []


@pytest.mark.feature("lab-missing-manifest-fails")
@pytest.mark.parametrize("missing", ["digest", "mismatch"])
def test_a_lease_with_a_wrong_manifest_identity_is_still_refused(tmp_path: Path, missing: str) -> None:
    unit = replace(_unit(), manifest_digest="" if missing == "digest" else "wrong")
    lease = worker.Lease("job", "token", HEAD_A, unit, 1, 1500, BASE, BASE)
    pod = support.pod_of(tmp_path, support.FakeWorktrees({}))
    suite = executors.Suite(tmp_path / "absent", tmp_path / "flakes")
    with pytest.raises(executors.ManifestRefused):
        executors.tests(pod, suite, lease, pod.runs)


MUTANT = Unit("mutant", key("mutant", 4), ("scripts.alpha.x_first__mutmut_1",), '["tests/test_alpha.py"]')
KINDS = pytest.mark.parametrize("unit", [_unit(), MUTANT], ids=["test", "mutant"])


def _missing(lab: Callable[..., Run], unit: Unit) -> tuple[Run, str]:
    run = lab({HEAD_A: scheduler.Plan(TREE, BASE, {"unit": (unit,)})})
    run.push(HEAD_A)
    run.tick(1000)
    run.lab.objects.remove(unit_path(unit.kind, unit.key, "manifest"))
    (grant,) = run.lease()
    assert grant.unit.manifest == ""
    report = {"missing_manifest": unit.key, "seconds": 0.0}
    run.finish(grant, outcomes.MISSING_MANIFEST, report)
    run.tick(1100)
    return run, grant.job


@pytest.mark.feature("lab-missing-manifest-fails")
@KINDS
def test_a_unit_missing_its_manifest_fails_its_gate_names_it_and_stores_no_verdict(
    lab: Callable[..., Run], unit: Unit
) -> None:
    run, _ = _missing(lab, unit)
    grade = run.grade(HEAD_A)
    assert grade.units[f"{unit.kind}:{unit.key}"].outcome == outcomes.MISSING_MANIFEST
    assert run.lab.poster.moves(HEAD_A, "unit")[-1] == ("completed", "failure")
    summary = next(post[4].summary for post in reversed(run.lab.poster.posts) if post[1] == "unit")
    assert "units failed because their stored manifest expired before their lease" in summary
    assert "a requeue or a new push regrades them" in summary
    assert unit.key in summary
    assert run.store.get(unit.kind, unit.key) is None


@pytest.mark.feature("lab-missing-manifest-fails")
@KINDS
def test_a_job_that_ended_missing_its_manifest_starts_again_on_its_next_enqueue(
    lab: Callable[..., Run], unit: Unit
) -> None:
    run, job = _missing(lab, unit)
    assert run.engine.queue.enqueue((unit,), HEAD_A, {}, BASE, BASE) == [job]
    restarted = run.engine.queue.job(job)
    assert restarted is not None and restarted.state == "pending" and restarted.outcome == ""
