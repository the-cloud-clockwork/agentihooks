import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import scheduler, worktrees
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.webhooks import PLANT, HeadEvent
from tests.ci_lab import test_scheduler
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, HEAD_B, REPO, Run, plan, unit

lab = test_scheduler.lab

BOUND_S = 1.0


@pytest.fixture
def hanging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    """A remote whose helper never answers git and ends itself after three seconds, with the ref listing answered."""
    pid = tmp_path / "remote.pid"
    helper = tmp_path / "git-remote-hanging"
    helper.write_text(
        f"#!{sys.executable}\n"
        "import os, signal\n"
        "from pathlib import Path\n"
        f"Path({str(pid)!r}).write_text(str(os.getpid()))\n"
        "signal.alarm(3)\n"
        "signal.pause()\n"
    )
    helper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "hanging:file")
    monkeypatch.setattr(scheduler, "FETCH_TIMEOUT_S", BOUND_S, raising=False)
    monkeypatch.setattr(scheduler, "START_FETCH_TIMEOUT_S", BOUND_S, raising=False)
    real = subprocess.run

    def listed(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ["git", "ls-remote"]:
            return subprocess.CompletedProcess(argv, 0, f"{BASE}\trefs/heads/dev\n", "")
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", listed)
    try:
        yield "hanging::repo"
    finally:
        if pid.exists():
            with suppress(ProcessLookupError):
                os.kill(int(pid.read_text()), signal.SIGTERM)


def expander(tmp_path: Path) -> scheduler.MirrorExpander:
    return scheduler.MirrorExpander(
        tmp_path / "node",
        tmp_path / "stores",
        Toolchain("3.12", {}, "lock", "project", "worker:release", {}),
        Mock(return_value=None),
        Mock(return_value=None),
    )


def timed_out(line: str, prefix: str, sha: str) -> bool:
    """Whether an action line carries the prefix and the time out of the git fetch of the commit."""
    return line.startswith(f"{prefix}: Command '['git'") and f"{sha}:refs/lab/{sha}" in line and "timed out" in line


@pytest.mark.feature("lab-scheduler-git-fetch-bound")
@pytest.mark.parametrize("fallback", [False, True], ids=["origin", "lab-fallback"])
def test_mirror_fetch_times_out_against_a_hanging_remote(tmp_path: Path, hanging: str, fallback: bool) -> None:
    mirror = worktrees.Mirror(tmp_path / "node", tmp_path / "store", hanging, timeout_s=BOUND_S)
    if fallback:
        mirror = replace(
            mirror,
            remote=str(tmp_path / "missing.git"),
            lab=worktrees.Lab(hanging, "fixture-token"),
            repository="repo",
        )
    with pytest.raises(subprocess.TimeoutExpired) as failure:
        mirror.fetch(HEAD_A)
    assert failure.value.timeout <= BOUND_S
    assert failure.value.cmd[-2:] == [hanging, f"{HEAD_A}:refs/lab/{HEAD_A}"]


@pytest.mark.feature("lab-scheduler-git-fetch-bound")
@pytest.mark.parametrize(
    ("operation", "sha"), [("expand", HEAD_A), ("merge_base", BASE), ("dev_reaches", BASE), ("trusted", BASE)]
)
def test_each_expander_fetch_is_bounded(tmp_path: Path, hanging: str, operation: str, sha: str) -> None:
    source = expander(tmp_path)
    request = scheduler.GradeRequest(hanging, HEAD_A, BASE, scheduler.Priority.PROMOTION, ACTOR, False)
    calls: dict[str, Callable[[], object]] = {
        "expand": lambda: source.expand(request),
        "merge_base": lambda: source.merge_base(hanging, HEAD_A),
        "dev_reaches": lambda: source.dev_reaches(hanging, HEAD_A),
        "trusted": lambda: source.trusted(hanging),
    }
    with pytest.raises(subprocess.TimeoutExpired) as failure:
        calls[operation]()
    assert failure.value.cmd[-2:] == [hanging, f"{sha}:refs/lab/{sha}"]


@pytest.mark.feature("lab-scheduler-git-fetch-bound")
@pytest.mark.parametrize(("operation", "sha"), [("expand", HEAD_A), ("reachable", BASE)])
def test_tick_holds_a_hanging_fetch_and_continues_with_the_next_head(
    tmp_path: Path, hanging: str, monkeypatch: pytest.MonkeyPatch, lab: Callable[..., Run], operation: str, sha: str
) -> None:
    run = lab({HEAD_B: plan({"lint": (unit(1),)})}, quiet_ms=500)
    answered = run.lab.expander.expand
    source = expander(tmp_path)

    def expand(request: scheduler.GradeRequest) -> scheduler.Plan:
        return source.expand(replace(request, repo=hanging)) if request.head == HEAD_A else answered(request)

    def reachable(repo: str, head: str) -> bool:
        return source.reachable(hanging, head) if head == HEAD_A else True

    monkeypatch.setattr(run.lab.expander, operation, {"expand": expand, "reachable": reachable}[operation])
    run.push(HEAD_A)
    run.push(HEAD_B, lane="other")
    run.tick(1000)
    actions = run.tick(1500)
    assert [line for line in actions if timed_out(line, f"holding {HEAD_A}", sha)]
    held = [json.loads(raw) for raw in run.lab.client.hvals(scheduler.WAITING)]
    assert [(entry["request"]["head"], entry["unanswered"], entry["since"]) for entry in held] == [(HEAD_A, 1, 1500)]
    assert [grade.head for grade in run.grades()] == [HEAD_B]


@pytest.mark.feature("lab-scheduler-git-fetch-bound")
def test_a_required_frame_regrade_whose_fetch_hangs_is_held_and_keeps_its_grade(
    tmp_path: Path, hanging: str, monkeypatch: pytest.MonkeyPatch, lab: Callable[..., Run]
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    run.push(HEAD_A, event="pull_request")
    run.tick(1000)
    [old] = run.grades()
    source = expander(tmp_path)
    monkeypatch.setattr(run.lab.expander, "expand", lambda request: source.expand(replace(request, repo=hanging)))
    monkeypatch.setattr(scheduler, "PULL_REQUIRED", (*scheduler.PULL_REQUIRED, "release-job"))
    actions = run.tick(2000)
    assert [line for line in actions if timed_out(line, f"holding the required-frame regrade of {HEAD_A}", HEAD_A)]
    assert [grade.run for grade in run.grades()] == [old.run]


@pytest.mark.feature("lab-scheduler-git-fetch-bound")
def test_plant_names_a_timed_out_merge_base_and_continues_intake(
    tmp_path: Path, hanging: str, monkeypatch: pytest.MonkeyPatch, lab: Callable[..., Run]
) -> None:
    run = lab({HEAD_B: plan({"lint": (unit(1),)})}, quiet_ms=500)
    source = expander(tmp_path)
    monkeypatch.setattr(run.lab.expander, "merge_base", lambda repo, head: source.merge_base(hanging, head))
    run.lab.inbox.pending.append(scheduler.Head(HeadEvent(PLANT, REPO, HEAD_A, "", ACTOR, "pushed"), HEAD_A))
    run.push(HEAD_B, lane="other")
    named, received = run.tick(1000)
    assert timed_out(named, f"cannot resolve the dev merge base of plant head {HEAD_A}", BASE)
    assert received == f"received {HEAD_B} on other"
    assert list(run.lab.client.hkeys(scheduler.WAITING)) == [f"{REPO}|other|{int(scheduler.Priority.PROMOTION)}"]
