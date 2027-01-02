import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import requests

from scripts.ci_lab import checks, delivery, github_gate, outcomes, release_gate, scheduler, static_exclusions
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.leases import Grant, Leases
from scripts.ci_lab.objects import LocalObjects, upload_path
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Unit
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from tests.ci_lab import test_github_gate as played
from tests.ci_lab.test_delivery import block, tree
from tests.ci_lab.test_scheduler import (
    ACTOR,
    CHECK_RUNS,
    DELIVERY,
    HEAD_A,
    SLUG,
    FakeKube,
    FixtureToken,
    Inbox,
    Poster,
    Run,
    _commit,
    _drop,
    _gate,
    _no_tests,
    _unknown,
    fake_redis,
    github,
    plan,
    pull_plan,
    restarted,
    unit,
)
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import origin as unlisted

__all__ = ["unlisted"]

GATE = "Gate — Required"
SHADOW = "lab-shadow/required"
APP = "tcc-main-ci[bot]"
LISTED = {**DELIVERY["lab"], "authoritative": ["lint"]}
FLAGGED = json.dumps({"lab": {**LISTED, "gate_required": True}})
MUTANTS: dict[str, list[Unit]] = {"mutation": [unit(9, "mutant")]}
SCAN, NETWORK = "semgrep/scan", "semgrep/network"
UNSUPPLIED = "needs.other.outputs.value"
EXCLUDED = json.dumps({NETWORK: {"needs": ["network"], "reason": "fetches its rules"}})

TESTS = ".github/workflows/test.yml"

Origin = tuple[Path, str, str]


def workflow(*needs: str) -> str:
    """Return a Tests workflow whose gate needs the named jobs, or that has no gate when none is named."""
    jobs: dict[str, dict[str, object]] = {job: {} for job in ("promote", "sonar", "semgrep", "lint")}
    return json.dumps({"jobs": {**jobs, **({"gate-required": {"needs": list(needs)}} if needs else {})}})


@pytest.fixture
def origin(unlisted: Origin) -> Origin:
    repo = unlisted[0]
    delivered = {"delivery.yaml": json.dumps({"lab": LISTED}), static_exclusions.PATH: EXCLUDED}
    main = _commit(repo, {**delivered, TESTS: workflow("lint")})
    return repo, main, _commit(repo, {"src/a.py": "a = 5\n"})


@dataclass
class Engine:
    root: Path
    repo: Path
    quiet_ms: int = 0
    client: Any = field(default_factory=fake_redis)
    poster: Poster = field(default_factory=Poster)

    def start(self) -> tuple[scheduler.Scheduler, Inbox]:
        node = self.root / "node"
        if not node.exists():
            _git(self.root, "init", "-q", "--bare", str(node))
        toolchain = Toolchain("3.12", {}, "", "", "", {})
        expander = scheduler.MirrorExpander(node, self.root / "stores", toolchain, _no_tests, _unknown)
        inbox = Inbox()
        ports = scheduler.Ports(inbox, expander, lambda _repo: self.poster, frozenset[str], FakeKube())
        settings = scheduler.Settings(frozenset({ACTOR, APP}), self.quiet_ms)
        return scheduler.Scheduler(self.client, LocalObjects(self.root / "objects"), ports, settings), inbox

    def head(self, sha: str, base: str, lane: str, actor: str = APP, event: str = "pull_request") -> scheduler.Head:
        return scheduler.Head(HeadEvent(event, f"file://{self.repo}", sha, base, actor, "opened"), lane, "")

    def runs(self) -> list[str]:
        return [str(name).removeprefix(scheduler.GRADES) for name in self.client.keys(scheduler.GRADES + "*")]

    def required(self) -> list[str]:
        """Return the names the required check of every grade was opened under."""
        opened = [(gate, shadow) for _, gate, status, _, _, shadow in self.poster.posts if status == "queued"]
        return [name for name in (checks.name(gate, shadow) for gate, shadow in opened) if name in (GATE, SHADOW)]


@pytest.fixture
def engine(tmp_path: Path, origin: Origin, monkeypatch: pytest.MonkeyPatch) -> Engine:
    gates = [_gate("size", "lint", ("src",), ())]
    monkeypatch.setattr(scheduler, "discover", lambda workflow, registry, reusable: gates)
    monkeypatch.setattr(scheduler.MirrorExpander, "_pulled_mutation", lambda *_: dict(MUTANTS))
    return Engine(tmp_path, origin[0])


def snapshot(repo: Path, graded: str, parent: str, branch: str, extra: Mapping[str, str] | None = None) -> str:
    """Commit the graded tree on the parent, as the promotion does, with the extra files on top, and name it."""
    sha = _git(
        repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", f"{graded}^{{tree}}", "-p", parent, "-m", "p"
    ).strip()
    if extra:
        _git(repo, "checkout", "-q", "--detach", sha)
        sha = _commit(repo, dict(extra))
        _git(repo, "checkout", "-q", "dev")
    _git(repo, "update-ref", f"refs/heads/{branch}", sha)
    return sha


@pytest.mark.feature("lab-posts-gate-required")
def test_the_promotion_pull_request_of_a_flagged_tree_gets_the_required_gate_from_the_lab(
    engine: Engine, origin: Origin
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(head, main, lane))
    lab.tick(1000)
    assert {post[0] for post in engine.poster.posts} == {head}
    assert engine.required() == [GATE]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_promotion_without_its_delivery_file_is_refused_by_name_before_posting_the_main_gate(
    engine: Engine, origin: Origin
) -> None:
    repo, main, _ = origin
    graded = _drop(repo, "delivery.yaml")
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(head, main, lane))
    refusal = f"file://{repo} lacks lab inputs at {head}: delivery.yaml"
    actions = lab.tick(1000)
    assert f"cannot expand {head}: {refusal}" in actions
    assert "exit status" not in "\n".join(actions)
    [post] = engine.poster.posts
    assert post[0] == head
    assert post[1:4] == (scheduler.REQUIRED, "completed", "failure")
    assert refusal in post[4].summary
    assert "exit status" not in post[4].summary
    assert engine.required() == []


def _left_to_github(engine: Engine, head: str) -> dict[str, set[str]]:
    """Return the steps the text of each check of the head says the lab leaves to GitHub."""
    opened = {gate: output.summary for sha, gate, status, _, output, _ in engine.poster.posts if sha == head}
    told = {gate: text.partition("leaves these steps to GitHub's own run: ")[2] for gate, text in opened.items()}
    return {gate: set(text.partition(".")[0].split(", ")) - {""} for gate, text in told.items()}


@pytest.mark.feature("lab-posts-gate-required")
def test_the_listed_groups_alone_decide_the_gate_of_main_and_its_text_names_every_step_left_to_github(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates = [_gate("size", "lint", ("src",), ()), *(_gate(name, name, ("src",), ()) for name in (SCAN, NETWORK))]
    monkeypatch.setattr(scheduler, "discover", lambda workflow, registry, reusable: gates)
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending += [engine.head(head, main, lane), engine.head(graded, main, "feature", ACTOR)]
    lab.tick(1000)
    grades = {grade.head: grade for run in engine.runs() if (grade := lab.grade(run)) is not None}
    assert {job for job, units in grades[head].gates.items() if units} == {"lint"}
    assert {job for job, units in grades[graded].gates.items() if units} == {"lint", "semgrep", "mutation"}
    promoted, ordinary = _left_to_github(engine, head), _left_to_github(engine, graded)
    assert (promoted[checks.GATE_REQUIRED], promoted["lint"]) == ({SCAN, NETWORK}, set())
    assert (ordinary[scheduler.REQUIRED], ordinary["semgrep"], ordinary["lint"]) == ({NETWORK}, {NETWORK}, set())


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("listed", [[], ["lint", "type-gate"]], ids=["no-group", "a-group-with-nothing-to-grade"])
def test_a_flagged_promotion_gets_no_gate_of_main_unless_every_listed_group_grades_something(
    engine: Engine, origin: Origin, listed: list[str]
) -> None:
    repo = origin[0]
    main = _commit(repo, {"delivery.yaml": json.dumps({"lab": {**LISTED, "authoritative": listed}})})
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane), main, lane))
    lab.tick(1000)
    assert engine.required() == [SHADOW]


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize(
    ("group", "reads", "removed", "decides"),
    [
        ("lint", (), (), True),
        ("lint", (), ("lint/size",), False),
        ("lint", (UNSUPPLIED,), (), False),
        ("semgrep", (UNSUPPLIED,), ("semgrep/old",), True),
    ],
    ids=["whole", "a-removed-step", "a-step-the-lab-cannot-run", "another-group"],
)
def test_a_listed_group_the_lab_cannot_grade_whole_never_decides_the_gate_of_main(
    group: str, reads: tuple[str, ...], removed: tuple[str, ...], decides: bool
) -> None:
    steps = [replace(_gate(f"{group}/size", group, (), ()), reads=reads)]
    assert release_gate.ready({"lint"}, {"lint": [unit(1)]}, steps, removed) is decides


@pytest.mark.feature("lab-posts-gate-required")
def test_a_step_the_lab_cannot_run_is_named_as_left_to_github() -> None:
    steps = [_gate("lint/size", "lint", (), ()), replace(_gate("docs/links", "docs", (), ()), reads=(UNSUPPLIED,))]
    assert release_gate.share(steps, {"lint": 1, "docs": 2}, (), None) == ({"lint": 1, "docs": 2}, ("docs/links",))


NOT_GRADED = (
    "\nNot graded by the lab, though Gate — Required needs them (1): sonar."
    "\nNot graded by the lab, other jobs (2): promote, semgrep."
)


@pytest.mark.feature("lab-names-what-it-did-not-grade")
def test_the_required_check_names_each_job_the_lab_cannot_grade_and_says_not_graded(
    engine: Engine, origin: Origin
) -> None:
    repo = origin[0]
    main = _commit(repo, {TESTS: workflow("lint", "sonar")})
    head = _commit(repo, {"src/a.py": "a = 3\n"})
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(head, main, "feature", ACTOR))
    lab.tick(1000)
    shown = {gate: output for _, gate, _, _, output, _ in engine.poster.posts}
    assert shown[scheduler.REQUIRED].summary.endswith(NOT_GRADED)
    assert shown[scheduler.REQUIRED].title == "pull_request grade queued, needed jobs not graded: 1"
    assert "Not graded" not in shown["lint"].summary
    assert shown["lint"].title == "pull_request grade queued"


@pytest.mark.feature("lab-names-what-it-did-not-grade")
def test_a_check_whose_units_all_passed_stays_green_and_still_names_what_it_did_not_grade(
    lab: Callable[..., Run],
) -> None:
    named = replace(pull_plan({"lint": (unit(1),)}), ungraded={"promote": False, "sonar": True, "semgrep": False})
    run = lab({HEAD_A: named})
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    run.finish(run.lease()[0], outcomes.PASSED, {"seconds": 1.0})
    run.tick(1100)
    [(status, conclusion, output)] = [
        (status, conclusion, output)
        for _, gate, status, conclusion, output, _ in run.lab.poster.posts
        if (gate, status) == (scheduler.REQUIRED, "completed")
    ]
    assert (status, conclusion) == ("completed", "success")
    assert output.summary.endswith(NOT_GRADED)
    assert output.title == "pull_request grade completed, needed jobs not graded: 1"


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize(
    ("base", "own", "left", "name"),
    [
        (("lint", "sonar"), ("lint", "sonar"), {}, SHADOW),
        (("lint", "sonar"), ("lint", "sonar"), {"sonar": "the gate run holds it"}, GATE),
        (("lint",), ("lint", "sonar"), {}, SHADOW),
        (("lint", "sonar"), ("lint",), {}, SHADOW),
        ((), ("lint",), {}, SHADOW),
        (("lint",), (), {}, SHADOW),
    ],
    ids=["not-graded", "left-with-a-reason", "needed-by-the-head", "needed-by-the-base", "no-gate", "gate-removed"],
)
def test_the_lab_decides_no_release_while_a_job_the_gate_needs_is_neither_graded_nor_left_to_github(
    engine: Engine,
    origin: Origin,
    capsys: pytest.CaptureFixture[str],
    base: tuple[str, ...],
    own: tuple[str, ...],
    left: dict[str, str],
    name: str,
) -> None:
    repo = origin[0]
    main = _commit(repo, {TESTS: workflow(*base), "docs/base.md": "base\n"})
    flagged = json.dumps({"lab": {**LISTED, "gate_required": True, "left_to_gate_run": left}})
    graded = _commit(repo, {"delivery.yaml": flagged, TESTS: workflow(*own), "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane), main, lane))
    lab.tick(1000)
    assert engine.required() == [name]
    told = "the lab does not decide the release" in capsys.readouterr().out
    assert told is (name == SHADOW)


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize(
    ("actor", "event", "lane"),
    [
        (ACTOR, "pull_request", "promotion/{graded}"),
        (APP, "notice", "promotion/{graded}"),
        (APP, "pull_request", "feature"),
        (APP, "pull_request", "promotion/{graded}-again"),
        (APP, "pull_request", "fork:promotion/{graded}"),
        (APP, "pull_request", "promotion/abc"),
    ],
    ids=["another-author", "a-notice", "another-branch", "a-longer-branch", "a-fork", "no-revision"],
)
def test_a_flagged_head_that_is_no_promotion_of_the_app_keeps_the_lab_name(
    engine: Engine, origin: Origin, actor: str, event: str, lane: str
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(graded, main, lane.format(graded=graded), actor, event))
    lab.tick(1000)
    assert engine.required() == [SHADOW]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_promotion_whose_tree_sets_no_flag_keeps_the_lab_name(engine: Engine, origin: Origin) -> None:
    repo, main, graded = origin
    lane = f"promotion/{graded}"
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane), main, lane))
    lab.tick(1000)
    assert engine.required() == [SHADOW]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_commit_on_top_of_the_promotion_branch_never_gets_the_required_gate(engine: Engine, origin: Origin) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane, {"src/a.py": "a = 4\n"}), main, lane))
    lab.tick(1000)
    assert engine.required() == [SHADOW]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_promotion_builds_no_mutation_unit_and_an_ordinary_pull_request_still_does(
    engine: Engine, origin: Origin
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending += [engine.head(head, main, lane), engine.head(graded, main, "feature", ACTOR)]
    lab.tick(1000)
    grades = {grade.head: grade for run in engine.runs() if (grade := lab.grade(run)) is not None}
    promoted, ordinary = grades[head], grades[graded]
    assert promoted.gates["mutation"] == []
    assert [slot.kind for slot in promoted.units.values()] == ["static"]
    assert len(ordinary.gates["mutation"]) == 1


@pytest.mark.feature("lab-promotion-goes-first")
def test_the_units_of_a_promotion_lease_before_every_unit_a_branch_already_waits_for(
    engine: Engine, origin: Origin
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(graded, main, "feature", ACTOR))
    lab.tick(1000)
    inbox.pending.append(engine.head(head, main, lane))
    lab.tick(2000)
    assert [job.partition(":")[0] for job in lab.queue.pending()] == [head, graded, graded]


@pytest.mark.feature("lab-promotion-goes-first")
def test_a_waiting_promotion_starts_before_a_branch_that_waits_longer(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    monkeypatch.setattr(scheduler, "STARTS_PER_PASS", 1)
    engine.quiet_ms = 500
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(graded, main, "feature", ACTOR))
    lab.tick(1000)
    inbox.pending.append(engine.head(head, main, lane))
    lab.tick(1100)
    assert engine.runs() == []
    lab.tick(2000)
    started = [grade.head for run in engine.runs() if (grade := lab.grade(run)) is not None]
    assert started == [head]


@pytest.mark.feature("lab-promotion-reuses-gate-run")
@pytest.mark.parametrize(
    ("moved", "reads", "held"),
    [
        ({}, (), []),
        ({"docs/base.md": "moved\n"}, (), ["size"]),
        ({}, ("github.event.pull_request.head.sha",), ["size"]),
    ],
    ids=["the-same-trees", "another-grader-tree", "a-step-that-reads-the-commit"],
)
def test_a_promotion_takes_the_verdicts_of_the_grade_on_dev_of_the_same_trees(
    engine: Engine,
    origin: Origin,
    monkeypatch: pytest.MonkeyPatch,
    moved: dict[str, str],
    reads: tuple[str, ...],
    held: list[str],
) -> None:
    gates = [replace(_gate("size", "lint", ("src",), ("src",)), reads=reads)]
    monkeypatch.setattr(scheduler, "discover", lambda workflow, registry, reusable: gates)
    repo, before, _ = origin
    promoted = _commit(repo, {"src/b.py": "b = 1\n"})
    graded = _commit(repo, {"src/a.py": "a = 3\n"})
    main = snapshot(repo, promoted, before, "main", moved)
    lane = f"promotion/{graded}"
    head = snapshot(repo, graded, main, lane)
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(graded, promoted, "feature", ACTOR))
    lab.tick(1000)
    [on_dev] = [grade for run in engine.runs() if (grade := lab.grade(run)) is not None]
    for slot in on_dev.units.values():
        lab.store.put(Verdict(slot.kind, slot.key, True, False, 1.0), {}, b"")
    inbox.pending.append(engine.head(head, main, lane))
    lab.tick(2000)
    [promotion] = [grade for run in engine.runs() if (grade := lab.grade(run)) is not None and grade.head == head]
    assert promotion.grader == main
    assert [slot.members[0] for slot in promotion.units.values()] == ["size"]
    assert [slot.members[0] for slot in promotion.units.values() if slot.outcome != outcomes.PASSED] == held


@pytest.mark.feature("lab-posts-gate-required")
def test_a_scheduler_restarted_in_the_quiet_window_still_posts_the_required_gate(
    engine: Engine, origin: Origin
) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    engine.quiet_ms = 500
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane), main, lane))
    lab.tick(1000)
    assert engine.required() == []
    again, _ = engine.start()
    again.tick(2000)
    assert engine.required() == [GATE]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_promotion_graded_again_under_new_rules_keeps_the_required_gate(engine: Engine, origin: Origin) -> None:
    repo, main, _ = origin
    graded = _commit(repo, {"delivery.yaml": FLAGGED, "src/a.py": "a = 3\n"})
    lane = f"promotion/{graded}"
    lab, inbox = engine.start()
    inbox.pending.append(engine.head(snapshot(repo, graded, main, lane), main, lane))
    lab.tick(1000)
    (run,) = engine.runs()
    key = scheduler.GRADES + run
    stored = scheduler.grade_document(engine.client.hgetall(key))
    stored["required"] = ["lint"]
    engine.client.delete(key)
    engine.client.set(key, json.dumps(stored))
    again, _ = engine.start()
    again.tick(2000)
    again.tick(3000)
    assert engine.required() == [GATE, GATE]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_restarted_scheduler_advances_the_required_gate_it_opened(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(requests, "request", github(calls))
    gated = replace(plan({"lint": (unit(1),)}), posts_gate=True)
    first = restarted(lab({HEAD_A: gated}), checks.Checks(SLUG, FixtureToken()))
    first.push(HEAD_A, event="pull_request", action="opened")
    first.tick(1000)
    poster = checks.Checks(SLUG, FixtureToken())
    again = restarted(first, poster)
    again.lease()
    again.tick(1100)
    assert poster.runs[(HEAD_A, checks.GATE_REQUIRED, first.grade(HEAD_A).run)] == (2, "in_progress")
    assert calls[-1] == ("PATCH", f"{CHECK_RUNS}/2")


@pytest.mark.feature("lab-posts-gate-required")
def test_a_repository_dispatch_cannot_post_the_required_gate() -> None:
    payload = {"sha": "a" * 40, "name": GATE, "status": "completed", "conclusion": "success"}
    with pytest.raises(ValueError, match="names a lab check run"):
        checks.dispatched({**payload, "details_url": "", "output": {}}, "2026-12-23T00:00:00Z")


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("value", [True, False])
def test_the_lab_block_accepts_a_boolean_gate_flag(tmp_path: Path, value: bool) -> None:
    assert delivery.lab(tree(tmp_path, block(gate_required=value)))["gate_required"] is value


@pytest.mark.feature("lab-posts-gate-required")
def test_the_lab_block_refuses_a_gate_flag_that_is_no_boolean(tmp_path: Path) -> None:
    with pytest.raises(delivery.DeliveryError, match="gate_required"):
        delivery.lab(tree(tmp_path, block(gate_required="yes")))


ROOT = Path(__file__).resolve().parents[2]
PLANT = json.loads((ROOT / "tests/ci_lab/plants/lint.json").read_text())
EDIT = PLANT["edits"][0]
PLANT_TEXT = PLANT["reason"].partition(":")[0]
DECIDING = ("lint", "type-gate", "test-count")
LEFT = ("sonar", "unit")
GATE_RUN, ANOTHER_RUN = 12, 13

Outcome = Callable[[Grant], tuple[str, str] | None]


def _import_order(source: str) -> subprocess.CompletedProcess[str]:
    options = ["check", "--no-cache", "--select", PLANT_TEXT, "--config", "pyproject.toml"]
    command = [sys.executable, "-m", "ruff", *options, "--stdin-filename", EDIT["path"], "-"]
    return subprocess.run(command, cwd=ROOT, input=source, capture_output=True, text=True, check=False)


def _plant_file() -> str:
    source = (ROOT / EDIT["path"]).read_text()
    assert EDIT["before"] in source, f"{EDIT['path']} no longer holds the lines the lint plant swaps"
    return source


def _promotion(
    engine: Engine,
    origin: Origin,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    sonar: str = "success",
    whole: bool = False,
) -> tuple[str, str, str, played.API]:
    gates = [_gate(job, job, (EDIT["path"] if job == "lint" else "src",), ()) for job in DECIDING]
    monkeypatch.setattr(scheduler, "discover", lambda workflow, registry, reusable: gates)
    jobs: dict[str, dict[str, object]] = {job: {} for job in ("promote", "semgrep", *DECIDING, *LEFT)}
    tests = json.dumps({"jobs": {**jobs, "gate-required": {"needs": [*DECIDING, *LEFT]}}})
    listed = {**LISTED, "authoritative": list(DECIDING)}
    repo = origin[0]
    main = _commit(repo, {"delivery.yaml": json.dumps({"lab": listed}), TESTS: tests})
    left = dict.fromkeys(LEFT, "the gate run holds it")
    flagged = {
        **listed,
        "gate_required": True,
        "left_to_gate_run": left,
        **({"whole_grade_required": True} if whole else {}),
    }
    graded = _commit(repo, {"delivery.yaml": json.dumps({"lab": flagged}), EDIT["path"]: source})
    head = snapshot(repo, graded, main, f"promotion/{graded}")
    runs = [played.run(head, number=ANOTHER_RUN), played.run(graded, number=GATE_RUN)]
    return main, graded, head, played.API(runs, [played.job("sonar", sonar), played.job("unit")])


def _leases(engine: Engine, lab: scheduler.Scheduler, now: int) -> tuple[LocalObjects, Leases]:
    objects = LocalObjects(engine.root / "objects")
    manifests = partial(scheduler.stored_manifest, objects)
    return objects, Leases(lab.queue, 1000, lambda: now, lambda _: None, 1, FakeKube(), manifests)


def _finish(engine: Engine, lab: scheduler.Scheduler, now: int, grants: list[Grant], outcome: Outcome) -> None:
    objects, leases = _leases(engine, lab, now)
    for grant in grants:
        if (ended := outcome(grant)) is not None:
            objects.write_once(upload_path(grant.job, "report"), b"{}")
            objects.write_once(upload_path(grant.job, "log"), ended[1].encode())
            assert leases.complete(grant.job, grant.token, ended[0])


def _work(engine: Engine, lab: scheduler.Scheduler, now: int, outcome: Outcome) -> list[Grant]:
    grants = _leases(engine, lab, now)[1].lease("worker", 16, frozenset(), 0)
    _finish(engine, lab, now, grants, outcome)
    return grants


def _ended(engine: Engine, head: str) -> dict[str, tuple[str, str | None, checks.Output]]:
    return {checks.name(post[1], post[5]): post[2:5] for post in engine.poster.posts if post[0] == head}


@pytest.mark.feature("lab-gate-of-main-catches-a-planted-fault")
@pytest.mark.parametrize(
    ("planted", "sonar", "lint", "gate"),
    [
        (True, "success", "failure", "failure"),
        (False, "success", "success", "success"),
        (False, "failure", "success", "failure"),
    ],
    ids=["planted", "clean-twin", "a-red-job-of-the-gate-run"],
)
def test_a_lint_fault_planted_on_a_promotion_head_turns_the_gate_the_lab_posts_red_and_its_lint_check_names_it(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, planted: bool, sonar: str, lint: str, gate: str
) -> None:
    source = _plant_file()
    if planted:
        source = source.replace(EDIT["before"], EDIT["after"])
    main, graded, head, github = _promotion(engine, origin, monkeypatch, source, sonar)
    lab, inbox = engine.start()
    lab.ports = replace(lab.ports, gate_results=github_gate.Reader(lambda _repo: github))
    inbox.pending.append(engine.head(head, main, f"promotion/{graded}"))
    lab.tick(1000)
    assert engine.required() == [GATE]

    def linted(grant: Grant) -> tuple[str, str]:
        if grant.unit.members[0] != "lint":
            return outcomes.PASSED, "passed"
        ran = _import_order(_git(engine.repo, "show", f"{grant.head}:{EDIT['path']}"))
        return (outcomes.FAILED if ran.returncode else outcomes.PASSED), ran.stdout

    grants = _work(engine, lab, 1000, linted)
    assert sorted(grant.unit.members[0] for grant in grants) == sorted(DECIDING)
    lab.tick(1100)
    ended = _ended(engine, head)
    assert ended[GATE][:2] == ("completed", gate)
    assert ended["lab/lint"][:2] == ("completed", lint)
    assert ended["lab/type-gate"][:2] == ended["lab/test-count"][:2] == ("completed", "success")
    assert any(PLANT_TEXT in text for _, text in ended["lab/lint"][2].logs) is planted
    assert f"\nsonar: {sonar}\n" in ended[GATE][2].summary
    assert "\nunit: success\n" in ended[GATE][2].summary
    read = [path for path in github.paths if "/jobs?" in path]
    assert read and all(f"runs/{GATE_RUN}/jobs?" in path for path in read)


@pytest.mark.feature("lab-gate-of-main-needs-the-whole-grade")
@pytest.mark.parametrize(
    ("flag", "whole", "gate", "told"),
    [
        (True, "", ("in_progress", None), "is not there"),
        (True, "running", ("in_progress", None), "still runs"),
        (True, outcomes.PASSED, ("completed", "success"), "ended success"),
        (True, outcomes.FAILED, ("completed", "failure"), "ended failure"),
        (False, "", ("completed", "success"), ""),
    ],
    ids=["no-whole-grade", "a-whole-grade-that-runs", "a-green-whole-grade", "a-red-whole-grade", "no-flag"],
)
def test_the_gate_the_lab_posts_for_main_needs_the_labs_whole_grade_of_the_promoted_revision(
    engine: Engine,
    origin: Origin,
    monkeypatch: pytest.MonkeyPatch,
    flag: bool,
    whole: str,
    gate: tuple[str, str | None],
    told: str,
) -> None:
    main, graded, head, github = _promotion(engine, origin, monkeypatch, _plant_file(), whole=flag)
    monkeypatch.setattr(scheduler.MirrorExpander, "_mutation", lambda *_: dict[str, list[Unit]]())
    lab, inbox = engine.start()
    lab.ports = replace(lab.ports, gate_results=github_gate.Reader(lambda _repo: github))
    if whole:
        inbox.pending.append(engine.head(graded, main, "dev", ACTOR, "push"))
        started = lab.tick(1000)
        assert lab.grades_of(graded), started
    if whole in (outcomes.PASSED, outcomes.FAILED):
        _work(engine, lab, 1000, lambda grant: (whole if grant.unit.members[0] == "lint" else outcomes.PASSED, "log"))
        lab.tick(1100)
    inbox.pending.append(engine.head(head, main, f"promotion/{graded}"))
    lab.tick(2000)
    _work(engine, lab, 2000, lambda grant: (outcomes.PASSED, "passed") if grant.head == head else None)
    lab.tick(2100)
    ended = _ended(engine, head)
    assert ended[GATE][:2] == gate
    assert [ended[f"lab/{job}"][:2] for job in DECIDING] == [("completed", "success")] * len(DECIDING)
    summary = ended[GATE][2].summary
    assert "\nsonar: success\n" in summary
    runs = [grade["run"] for grade in lab.grades_of(graded)]
    assert len(runs) == bool(whole)
    if not flag:
        assert "whole grade" not in summary
    elif whole:
        assert f"the lab's whole grade of {graded}, {told}: {runs[0]}." in summary
    else:
        assert f"the lab's whole grade of {graded}, {told}:" in summary


@pytest.mark.feature("lab-gate-of-main-needs-the-whole-grade")
def test_a_gate_that_waits_for_the_whole_grade_ends_once_that_grade_ended_and_is_read_again(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, graded, head, github = _promotion(engine, origin, monkeypatch, _plant_file(), whole=True)
    monkeypatch.setattr(scheduler.MirrorExpander, "_mutation", lambda *_: dict[str, list[Unit]]())
    lab, inbox = engine.start()
    lab.ports = replace(lab.ports, gate_results=github_gate.Reader(lambda _repo: github))
    inbox.pending += [engine.head(graded, main, "dev", ACTOR, "push"), engine.head(head, main, f"promotion/{graded}")]
    lab.tick(1000)
    taken = _work(engine, lab, 1000, lambda grant: (outcomes.PASSED, "passed") if grant.head == head else None)
    lab.tick(1100)
    assert _ended(engine, head)[GATE][:2] == ("in_progress", None)
    whole = [grant for grant in taken if grant.head == graded]
    assert whole
    _finish(engine, lab, 1200, whole, lambda grant: (outcomes.PASSED, "passed"))
    later = _work(engine, lab, 1200, lambda grant: (outcomes.PASSED, "passed"))
    assert {grant.head for grant in later} <= {graded}
    lab.tick(1300)
    assert _ended(engine, graded)["lab-shadow/required"][:2] == ("completed", "success")
    assert _ended(engine, head)[GATE][:2] == ("in_progress", None)
    lab.tick(1100 + github_gate.WHOLE_EVERY_MS)
    ended = _ended(engine, head)
    assert ended[GATE][:2] == ("completed", "success")
    assert f"the lab's whole grade of {graded}, ended success: " in ended[GATE][2].summary


@pytest.mark.feature("lab-gate-of-main-needs-the-whole-grade")
def test_of_the_whole_grades_of_a_revision_a_green_one_counts_first_then_one_that_runs_then_a_red_one() -> None:
    def grade(run: str, status: str, conclusion: str | None = None, **other: object) -> dict[str, object]:
        posted = {"required": {"status": status, "conclusion": conclusion}}
        return {"run": run, "class": "promotion", "lane": "dev", "superseded": False, "checks": posted, **other}

    red, running = grade("red", "completed", "failure"), grade("running", "in_progress")
    green = grade("green", "completed", "success")
    name = github_gate.WHOLE
    assert github_gate.whole([red, running, green]) == {name: "success", "_run": "green"}
    assert github_gate.whole([red, running]) == {name: "pending", "_run": "running"}
    assert github_gate.whole([red]) == {name: "failure", "_run": "red"}
    unposted = grade("unposted", "in_progress", refused_checks={"required": {"conclusion": "failure"}})
    assert github_gate.whole([unposted]) == {name: "failure", "_run": "unposted"}
    kept = grade("kept", "completed", "success", superseded=True)
    assert github_gate.whole([kept]) == {name: "success", "_run": "kept"}
    beside = [
        grade("gate", "completed", "success", **{"class": "pull_request"}),
        grade("branch", "completed", "success", lane="feature"),
        grade("replaced", "in_progress", superseded=True),
        grade("cancelled", "completed", "cancelled", superseded=True),
        grade("refused", "completed", "success", error="cannot expand"),
        {"run": "expired", "head": "a" * 40, "expired": True},
    ]
    assert github_gate.whole(beside) == {name: "pending"}


EF06_GATE: dict[str, Any] = {
    "run": "grade-v1-087d6b157567",
    "class": "pull_request",
    "lane": "gate/ef06fef7affbaeac94b9cdf3a9a9f62801a8c79c",
    "conclusion": "success",
    "superseded": False,
    "units": {"total": 44, "final": 44},
    "checks": {"required": {"status": "completed", "conclusion": "success"}},
}
EF06_WHOLE: dict[str, Any] = {
    "run": "grade-v1-c21931cfe6f4",
    "class": "promotion",
    "lane": "dev",
    "conclusion": "failure",
    "superseded": True,
    "units": {"total": 933, "final": 933},
    "checks": {
        "unit": {"status": "completed", "conclusion": "failure"},
        "mutation": {"status": "completed", "conclusion": "failure"},
        "required": {"status": "completed", "conclusion": "failure"},
    },
}


@pytest.mark.feature("red-whole-grade-refuses-promotion")
def test_a_red_whole_grade_a_newer_push_superseded_counts_and_one_cut_short_does_not() -> None:
    def other(run: str, status: str, conclusion: str | None, superseded: bool = True) -> dict[str, Any]:
        posted = {"required": {"status": status, "conclusion": conclusion}}
        return {**EF06_WHOLE, "run": run, "superseded": superseded, "checks": posted}

    name, red = github_gate.WHOLE, EF06_WHOLE["run"]
    assert github_gate.whole([EF06_GATE, EF06_WHOLE]) == {name: "failure", "_run": red}
    for cut in (
        other("stopped", "completed", "cancelled"),
        other("open", "in_progress", None),
        other("lost", "completed", "neutral"),
    ):
        assert github_gate.whole([cut]) == {name: "pending"}
        assert github_gate.whole([cut, EF06_WHOLE]) == {name: "failure", "_run": red}
    for superseded in (True, False):
        green = other("green", "completed", "success", superseded)
        assert github_gate.whole([EF06_WHOLE, green]) == {name: "success", "_run": "green"}
    again = other("again", "in_progress", None, superseded=False)
    assert github_gate.whole([EF06_WHOLE, again]) == {name: "pending", "_run": "again"}


@pytest.mark.feature("red-whole-grade-refuses-promotion")
def test_a_promotion_whose_whole_grade_ended_red_before_a_newer_push_is_refused(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, graded, head, github = _promotion(engine, origin, monkeypatch, _plant_file(), whole=True)
    monkeypatch.setattr(scheduler.MirrorExpander, "_mutation", lambda *_: dict[str, list[Unit]]())
    lab, inbox = engine.start()
    lab.ports = replace(lab.ports, gate_results=github_gate.Reader(lambda _repo: github))
    inbox.pending.append(engine.head(graded, main, "dev", ACTOR, "push"))
    lab.tick(1000)

    def red(grant: Grant) -> tuple[str, str]:
        return (outcomes.FAILED if grant.unit.members[0] == "lint" else outcomes.PASSED), "log"

    _work(engine, lab, 1000, red)
    lab.tick(1100)
    newer = _commit(origin[0], {EDIT["path"]: f"{_plant_file()}\n"})
    inbox.pending.append(engine.head(newer, graded, "dev", ACTOR, "push"))
    lab.tick(1200)
    [whole] = lab.grades_of(graded)
    assert whole["superseded"]
    assert whole["checks"]["required"] == {"status": "completed", "conclusion": "failure"}
    inbox.pending.append(engine.head(head, main, f"promotion/{graded}"))
    lab.tick(2000)
    _work(engine, lab, 2000, lambda grant: (outcomes.PASSED, "passed") if grant.head == head else None)
    lab.tick(2100)
    ended = _ended(engine, head)
    assert ended[GATE][:2] == ("completed", "failure")
    assert f"the lab's whole grade of {graded}, ended failure: {whole['run']}." in ended[GATE][2].summary


@pytest.mark.feature("lab-gate-of-main-needs-the-whole-grade")
@pytest.mark.parametrize("value", [True, False])
def test_the_lab_block_accepts_a_boolean_whole_grade_flag(tmp_path: Path, value: bool) -> None:
    assert delivery.lab(tree(tmp_path, block(whole_grade_required=value)))["whole_grade_required"] is value


@pytest.mark.feature("lab-gate-of-main-needs-the-whole-grade")
def test_the_lab_block_refuses_a_whole_grade_flag_that_is_no_boolean(tmp_path: Path) -> None:
    with pytest.raises(delivery.DeliveryError, match="whole_grade_required"):
        delivery.lab(tree(tmp_path, block(whole_grade_required="yes")))
