import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
import requests

from scripts.ci_lab import checks, delivery, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.units import Unit
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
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
    _gate,
    _no_tests,
    _unknown,
    fake_redis,
    github,
    plan,
    restarted,
    unit,
)
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import origin as origin

GATE = "Gate — Required"
SHADOW = "lab-shadow/required"
APP = "tcc-main-ci[bot]"
FLAGGED = json.dumps({"lab": {**DELIVERY["lab"], "gate_required": True}})
MUTANTS: dict[str, list[Unit]] = {"mutation": [unit(9, "mutant")]}

Origin = tuple[Path, str, str]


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
