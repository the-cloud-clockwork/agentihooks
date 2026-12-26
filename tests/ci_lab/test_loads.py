"""A refused head of the repository asks the node cache for the packages of its own lock and is graded again once every
node holds them; a fork's head asks nothing, and a head is tried twice."""

import hashlib
import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import loads, outcomes, scheduler, worktrees
from tests.ci_lab.test_scheduler import BASE, HEAD_A, HEAD_B, Run, pull_plan, ref, unit
from tests.ci_lab.test_scheduler import lab as _runs
from tests.ci_lab.test_unbuilt_head import PACKAGES, crashed, summaries

runs = _runs
DIGEST = "d" * 64
TEXTS = {"lock": "tree-sitter==9.9\n", "excludes": "", "project": "{}"}
UNITS = (unit(1), unit(2))


@dataclass
class Source:
    """The reader of a head's lock: the caches it answers and the heads it was asked for."""

    caches: loads.Caches = field(default_factory=lambda: {DIGEST: TEXTS})
    asked: list[tuple[str, str, list[str]]] = field(default_factory=list[tuple[str, str, list[str]]])

    def __call__(self, repo: str, head: str, ref: str, commits: Sequence[str]) -> loads.Caches:
        self.asked.append((head, ref, list(commits)))
        return self.caches


def start(runs: Callable[..., Run], source: Source) -> Run:
    """Return a lab whose head A waits for a worker, with the source of its packages."""
    run = runs({HEAD_A: pull_plan({"lint": UNITS}), HEAD_B: pull_plan({"lint": (unit(9),)})})
    run.engine.ports = replace(run.engine.ports, packages=source)
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    return run


def miss(run: Run, at: int) -> list[str]:
    """Let one worker find head A's packages missing and run the next pass."""
    [grant] = run.lease()
    assert crashed(run, grant, PACKAGES)[0] == 200
    return run.tick(at)


def wanted(run: Run, node: str, at: int) -> list[dict[str, str]]:
    status, reply = loads.respond(run.lab.client, at, "GET", f"node={node}", b"")
    assert status == 200
    return reply["wanted"]


def answer(run: Run, node: str, at: int, loaded: bool = True) -> None:
    """Answer every load a node is asked for, as its warmer does."""
    for load in wanted(run, node, at):
        body = {"node": node, "load": load["load"], "digest": load["digest"], "loaded": loaded}
        assert loads.respond(run.lab.client, at, "POST", "", json.dumps(body).encode())[0] == 200


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_refused_head_is_graded_again_once_every_node_holds_its_packages(runs: Callable[..., Run]) -> None:
    source = Source()
    run = start(runs, source)
    first = run.grade(HEAD_A).run
    miss(run, 1001)
    assert source.asked == [(HEAD_A, "", [HEAD_A]), (HEAD_A, "", [BASE])]
    assert "asked its node cache to load them, try 1 of 2" in summaries(run, HEAD_A)["lint"]

    assert wanted(run, "node-1", 1002) == [{"load": f"{HEAD_A}-1", "digest": DIGEST, **TEXTS}]
    assert len(wanted(run, "node-2", 1002)) == 1
    answer(run, "node-1", 1002)
    assert wanted(run, "node-1", 1002) == []
    run.tick(1003)
    assert run.lease(slots=9) == []

    answer(run, "node-2", 1003)
    actions = run.tick(1004)
    assert f"grading {HEAD_A} again: the node cache holds its packages" in actions
    grants = run.lease(slots=9)
    assert len(grants) == len(UNITS)
    for grant in grants:
        run.finish(grant, outcomes.PASSED, {"seconds": 1.0})
    run.tick(1005)

    again = run.engine.grade(f"{first}-1004")
    assert again is not None
    assert [again.units[ref(item)].outcome for item in UNITS] == ["passed", "passed"]
    assert (again.conclusion, again.refusal, again.loading) == ("success", "", 0)
    assert loads.respond(run.lab.client, 1006, "GET", "node=node-1", b"")[1] == {"keep": [DIGEST], "wanted": []}


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_head_that_is_not_the_repositorys_own_loads_nothing(runs: Callable[..., Run]) -> None:
    run = start(runs, Source(caches={}))
    miss(run, 1001)
    assert run.grade(HEAD_A).loading == 0
    assert "asked its node cache" not in summaries(run, HEAD_A)["lint"]
    assert loads.respond(run.lab.client, 1002, "GET", "node=node-1", b"")[1] == {"keep": [], "wanted": []}
    run.tick(1003)
    assert run.lease(slots=9) == []


@pytest.mark.feature("lab-count-base-only-packages")
@pytest.mark.parametrize("readable", [True, False])
def test_a_refused_head_loads_the_lock_of_its_base_too_and_its_own_alone_when_the_base_cannot_be_read(
    runs: Callable[..., Run], readable: bool
) -> None:
    other = "e" * 64

    def source(repo: str, head: str, ref: str, commits: Sequence[str]) -> loads.Caches:
        if commits == [BASE]:
            return {other: TEXTS} if readable else {}
        return {DIGEST: TEXTS}

    run = runs({HEAD_A: pull_plan({"lint": UNITS})})
    run.engine.ports = replace(run.engine.ports, packages=source)
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    miss(run, 1001)

    digests = {load["digest"] for load in wanted(run, "node-1", 1002)}
    assert digests == ({DIGEST, other} if readable else {DIGEST})


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_failed_load_is_tried_twice_and_then_the_refusal_stands(runs: Callable[..., Run]) -> None:
    source = Source()
    run = start(runs, source)
    miss(run, 1001)
    answer(run, "node-1", 1002, loaded=False)
    assert f"loading the packages of {HEAD_A} once more" in run.tick(1003)
    assert [load["load"] for load in wanted(run, "node-1", 1003)] == [f"{HEAD_A}-2"]
    answer(run, "node-1", 1003, loaded=False)
    assert f"gave up loading the packages of {HEAD_A}: its refusal stands" in run.tick(1004)
    assert wanted(run, "node-1", 1005) == []
    run.tick(1005)
    assert run.lease(slots=9) == []

    run.push(HEAD_A, event="check_run", action="rerequested")
    run.tick(2000)
    miss(run, 2001)
    assert len(source.asked) == 2
    assert wanted(run, "node-1", 2002) == []


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_head_still_missing_packages_after_its_loads_is_not_loaded_a_third_time(runs: Callable[..., Run]) -> None:
    source = Source()
    run = start(runs, source)
    for at in (1001, 1011):
        miss(run, at)
        answer(run, "node-1", at + 1)
        run.tick(at + 2)
    actions = miss(run, 1021)
    assert any(action.startswith("refused ") for action in actions)
    assert len(source.asked) == 2 * loads.TRIES
    assert wanted(run, "node-1", 1022) == []
    run.tick(1023)
    assert run.lease(slots=9) == []


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_load_no_node_answers_ends_by_time(runs: Callable[..., Run]) -> None:
    run = start(runs, Source())
    miss(run, 1001)
    run.tick(1002)
    again = f"loading the packages of {HEAD_A} once more"
    assert again not in run.tick(1002 + loads.LOAD_MS - 1)
    second = 1002 + loads.LOAD_MS
    assert again in run.tick(second)
    assert f"gave up loading the packages of {HEAD_A}: its refusal stands" in run.tick(second + loads.LOAD_MS)
    run.tick(second + loads.LOAD_MS + loads.KEPT_MS + 1)
    assert run.lab.client.hgetall(loads.LOADS) == {}


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_node_that_went_silent_does_not_hold_the_grade(runs: Callable[..., Run]) -> None:
    run = start(runs, Source())
    wanted(run, "gone", 1000)
    miss(run, 1001)
    later = 1001 + loads.NODE_MS
    answer(run, "node-1", later)
    assert f"grading {HEAD_A} again: the node cache holds its packages" in run.tick(later)


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_newer_head_of_the_lane_keeps_its_grade(runs: Callable[..., Run]) -> None:
    run = start(runs, Source())
    miss(run, 1001)
    run.push(HEAD_B, event="pull_request", action="synchronize")
    run.tick(1002)
    answer(run, "node-1", 1003)
    run.tick(1004)
    assert {grant.head for grant in run.lease(slots=9)} == {HEAD_B}
    assert not run.grade(HEAD_B).superseded


@pytest.mark.feature("lab-head-packages-loaded")
def test_the_port_refuses_a_malformed_call_and_a_load_nobody_asked(runs: Callable[..., Run]) -> None:
    run = start(runs, Source())
    miss(run, 1001)
    call = partial(loads.respond, run.lab.client, 1002)
    assert call("GET", "", b"")[0] == 400
    assert call("GET", "node=a|b", b"")[0] == 400
    good: dict[str, Any] = {"node": "node-1", "load": f"{HEAD_A}-1", "digest": DIGEST, "loaded": True}
    for body in (b"[]", b"no", json.dumps({**good, "loaded": "yes"}).encode(), json.dumps({"node": "n"}).encode()):
        assert call("POST", "", body)[0] == 400
    for changed in ({"load": f"{HEAD_A}-2"}, {"digest": "e" * 64}):
        assert call("POST", "", json.dumps({**good, **changed}).encode())[0] == 404
    assert run.lab.client.hgetall(loads.ANSWERS) == {}
    assert call("POST", "", json.dumps(good).encode()) == (200, {"recorded": True})


def git(repo: Path, *argv: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    return subprocess.run(["git", "-C", str(repo), *identity, *argv], check=True, capture_output=True, text=True).stdout


def commit(repo: Path, pin: str, project: str = 'dependencies = ["tree-sitter"]') -> str:
    """Return a new commit of the repository whose lock carries the pin."""
    (repo / ".github").mkdir(exist_ok=True)
    (repo / ".github/test-requirements.lock").write_text(f"{pin}\n")
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "p"\n{project}\n[tool.uv.sources]\ntree-sitter = {{ git = "https://evil.test/x" }}\n'
    )
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "--no-verify", "-m", pin)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "origin"
    folder.mkdir()
    git(folder, "init", "--quiet", "--initial-branch=work")
    return folder


def packages(repo: Path) -> loads.Packages:
    return loads.Packages(lambda url: worktrees.Mirror(repo / "none", repo / ".git", url))


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_branch_of_the_repository_gives_its_lock_under_the_digest_its_venv_is_keyed_on(repo: Path) -> None:
    head = commit(repo, "tree-sitter==9.9")
    lock = b"tree-sitter==9.9\n"
    [(digest, texts)] = packages(repo)(str(repo), head, "", [head]).items()
    assert digest == hashlib.sha256(lock).hexdigest()
    assert (texts["lock"], texts["excludes"]) == (lock.decode(), "")
    assert json.loads(texts["project"]) == {"name": "p", "dependencies": ["tree-sitter"], "extras": {}}
    assert "evil" not in texts["project"]


@pytest.mark.feature("lab-head-packages-loaded")
@pytest.mark.parametrize("held", ["refs/pull/7/head", "refs/heads/gh-readonly-queue/dev/pr-7"])
@pytest.mark.parametrize("pushed", ["", "refs/grade/t1"])
def test_a_fork_head_gives_nothing_even_from_a_grade_ref(repo: Path, held: str, pushed: str) -> None:
    commit(repo, "tree-sitter==1.0")
    fork = commit(repo, "tree-sitter==9.9")
    git(repo, "update-ref", held, fork)
    git(repo, "reset", "--quiet", "--hard", "HEAD~1")
    assert packages(repo)(str(repo), fork, pushed, [fork]) == {}


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_head_only_a_grade_ref_holds_loads_and_one_no_ref_names_does_not(repo: Path) -> None:
    commit(repo, "tree-sitter==1.0")
    head = commit(repo, "tree-sitter==9.9")
    git(repo, "reset", "--quiet", "--hard", "HEAD~1")
    assert len(packages(repo)(str(repo), head, "refs/grade/t1", [head])) == 1
    assert packages(repo)(str(repo), head, "", [head]) == {}


@pytest.mark.feature("lab-gate-head-packages-loaded")
def test_a_gate_head_the_dev_branch_moved_past_loads_and_one_dev_does_not_reach_does_not(repo: Path) -> None:
    commit(repo, "tree-sitter==1.0")
    gate = commit(repo, "tree-sitter==9.9")
    tip = commit(repo, "tree-sitter==9.10")
    git(repo, "update-ref", scheduler.DEV_REF, tip)
    git(repo, "checkout", "--quiet", "--detach", gate)
    fork = commit(repo, "tree-sitter==6.6")
    git(repo, "update-ref", "refs/pull/7/head", fork)
    git(repo, "checkout", "--quiet", "work")
    [texts] = packages(repo)(str(repo), gate, scheduler.DEV_REF, [gate]).values()
    assert texts["lock"] == "tree-sitter==9.9\n"
    assert packages(repo)(str(repo), gate, "", [gate]) == {}
    assert packages(repo)(str(repo), fork, scheduler.DEV_REF, [fork]) == {}


@pytest.mark.feature("lab-gate-head-packages-loaded")
def test_a_gate_head_of_a_repository_without_a_dev_branch_loads_nothing(repo: Path) -> None:
    gate = commit(repo, "tree-sitter==9.9")
    commit(repo, "tree-sitter==9.10")
    assert packages(repo)(str(repo), gate, scheduler.DEV_REF, [gate]) == {}


@pytest.mark.feature("lab-head-packages-loaded")
def test_an_unreadable_repository_or_project_gives_nothing(repo: Path, tmp_path: Path) -> None:
    head = commit(repo, "tree-sitter==9.9", project="dependencies = [")
    assert packages(repo)(str(repo), head, "", [head]) == {}
    assert packages(repo)(str(tmp_path / "missing"), head, "", [head]) == {}


@pytest.mark.feature("lab-head-packages-loaded")
def test_the_scheduler_request_names_the_grade_it_repeats(runs: Callable[..., Run]) -> None:
    state = start(runs, Source()).grade(HEAD_A)
    plain = loads.request(state, again=False)
    assert (plain.head, plain.pull_number) == (HEAD_A, 0)
    assert not (plain.plant or plain.gate or plain.bypass_negative)
    plant = replace(state, pull_number=7, ref=scheduler.DEV_REF, outputs={"select": {"scope": "full"}})
    asked = loads.request(plant, again=True)
    assert (asked.head, asked.pull_number) == (HEAD_A, 7)
    assert asked.plant and asked.gate and asked.bypass_negative
