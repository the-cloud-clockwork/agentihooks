import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import evidence, open_pulls, reconciliation, scheduler, stale_heads
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import PLANT_PREFIX, HeadEvent
from tests.ci_lab.test_plant_intake import Bases
from tests.ci_lab.test_scheduler import (
    ACTOR,
    BASE,
    HEAD_A,
    HEAD_B,
    REPO,
    SLUG,
    Consumer,
    Expander,
    FakeKube,
    Inbox,
    Lab,
    Run,
    fake_redis,
    plan,
    pull_plan,
    unit,
)

GITHUB = f"https://github.com/{SLUG}"
NOW = 100_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MERGE = "f" * 40


def _iso(ms: int) -> str:
    return (EPOCH + timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _pull(sha: str, updated_ms: int, number: int = 7, lane: str = "feature", author: str = ACTOR) -> Mapping[str, Any]:
    return {
        "number": number,
        "head": {"sha": sha, "ref": lane, "label": f"the-cloud-clockwork:{lane}"},
        "base": {"sha": BASE, "label": "the-cloud-clockwork:dev", "repo": {"html_url": REPO}},
        "user": {"login": author},
        "updated_at": _iso(updated_ms),
    }


@dataclass
class FakeReader:
    pulls: dict[str, list[Mapping[str, Any]]] = field(default_factory=dict)
    commits: dict[str, int] = field(default_factory=dict)
    failing: dict[str, Exception] = field(default_factory=dict)
    commit_failing: dict[str, Exception] = field(default_factory=dict)
    listed: list[str] = field(default_factory=list)
    read: list[str] = field(default_factory=list)
    tips: dict[str, str] = field(default_factory=dict[str, str])
    pushes: dict[str, tuple[int, str]] = field(default_factory=dict[str, tuple[int, str]])
    plants_failing: list[OSError] = field(default_factory=list[OSError])
    asked: list[str] = field(default_factory=list[str])
    running: list[tuple[int, HeadEvent]] = field(default_factory=list[tuple[int, HeadEvent]])
    gates_failing: list[OSError] = field(default_factory=list[OSError])

    def gates(self, repo: str) -> list[tuple[datetime, HeadEvent]]:
        if self.gates_failing:
            raise self.gates_failing.pop()
        return [(EPOCH + timedelta(milliseconds=at_ms), event) for at_ms, event in self.running]

    def plant(self, sha: str, at_ms: int, actor: str = ACTOR) -> None:
        self.tips[f"{PLANT_PREFIX}{sha}"] = sha
        self.pushes[sha] = (at_ms, actor)

    def plants(self, repo: str) -> dict[str, str]:
        if self.plants_failing:
            raise self.plants_failing.pop()
        return dict(self.tips)

    def pushed(self, repo: str, ref: str, sha: str) -> tuple[datetime, str]:
        assert self.tips[ref] == sha
        self.asked.append(sha)
        if sha not in self.pushes:
            raise OSError("github is down")
        at_ms, actor = self.pushes[sha]
        return EPOCH + timedelta(milliseconds=at_ms), actor

    def __call__(self, repo: str) -> list[Mapping[str, Any]]:
        self.listed.append(repo)
        if repo in self.failing:
            raise self.failing[repo]
        return self.pulls.get(repo, [])

    def committed(self, repo: str, sha: str) -> datetime:
        self.read.append(sha)
        if sha in self.commit_failing:
            raise self.commit_failing[sha]
        return EPOCH + timedelta(milliseconds=self.commits[sha])


@dataclass
class ReconcilingLab(Lab):
    reader: FakeReader | None = None
    served: frozenset[str] | None = frozenset({SLUG})

    def build(self, quiet_ms: int, retries: Policy) -> scheduler.Scheduler:
        ports = scheduler.Ports(
            self.inbox, self.expander, self.checks, self.hotfixes, self.kube, open_pulls=self.reader
        )
        settings = scheduler.Settings(frozenset({ACTOR}), quiet_ms, retries, served=self.served)
        return scheduler.Scheduler(self.client, self.objects, ports, settings)


@pytest.fixture
def lab(tmp_path: Path) -> Callable[..., Run]:
    def make(
        plans: dict[str, scheduler.Plan],
        reader: FakeReader | None,
        served: frozenset[str] | None = frozenset({SLUG}),
        quiet_ms: int = 0,
    ) -> Run:
        state = ReconcilingLab(
            fake_redis(), LocalObjects(tmp_path / "objects"), Inbox(), Expander(plans), reader=reader, served=served
        )
        return Run(state, state.build(quiet_ms, Policy()))

    return make


def _restarted(run: Run, reader: FakeReader | None, quiet_ms: int = 0) -> Run:
    assert isinstance(run.lab, ReconcilingLab)
    run.lab.reader = reader
    return Run(run.lab, run.lab.build(quiet_ms, Policy()))


def _merging(run: Run) -> Run:
    run.engine.ports = replace(run.engine.ports, merges=lambda repo, number, head: (MERGE, BASE))
    return run


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_head_whose_event_never_arrived_is_taken_in_on_the_first_pass(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = _merging(lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=500))
    run.cache(unit(1))
    actions = run.tick(NOW)
    assert actions == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]
    name = f"{REPO}|feature|{int(Priority.PULL_REQUEST)}"
    held = json.loads(run.lab.client.hget(scheduler.WAITING, name))
    assert (held["lane"], held["ref"], held["since"]) == ("feature", "", NOW)
    assert (held["request"]["base"], held["request"]["actor"]) == (BASE, ACTOR)
    run.tick(NOW + 600)
    grade = run.grade(HEAD_A)
    assert (grade.conclusion, grade.pull_number, grade.graded_commit) == ("success", 7, MERGE)
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "success")]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_head_that_is_waiting_is_left_alone(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, None, quiet_ms=10_000)
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    run.tick(NOW)
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: NOW - 1000})
    again = _restarted(run, reader, quiet_ms=10_000)
    assert again.tick(NOW + 1000) == []
    assert reader.read == []
    assert reader.listed == [SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_head_with_a_live_grade_is_left_alone(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, None, quiet_ms=0)
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    run.tick(NOW)
    assert run.lab.client.smembers(scheduler.LIVE) != set()
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: NOW - 1000})
    again = _restarted(run, reader)
    assert again.tick(NOW + 1000) == []
    assert reader.read == []


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_head_with_an_evidence_marker_of_a_completed_grade_is_left_alone(lab: Callable[..., Run]) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, None, quiet_ms=0)
    run.cache(unit(1))
    run.push(HEAD_A, lane="feature", event="pull_request", action="opened")
    run.tick(NOW)
    assert run.lab.client.smembers(scheduler.LIVE) == set()
    assert run.lab.objects.keys(evidence.head_prefix(HEAD_A)) != []
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: NOW - 1000})
    again = _restarted(run, reader)
    assert again.tick(NOW + 1000) == []
    assert reader.read == []


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_recency_bound_is_inclusive(lab: Callable[..., Run]) -> None:
    old = NOW - reconciliation.RECENT_MS - 1
    boundary = NOW - reconciliation.RECENT_MS
    reader = FakeReader(
        {SLUG: [_pull(HEAD_A, old, number=7), _pull(HEAD_B, boundary, number=8)]},
        {HEAD_A: NOW - 1000, HEAD_B: NOW - 1000},
    )
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})}, reader, quiet_ms=10_000)
    actions = run.tick(NOW)
    assert actions == [
        f"reconciled {HEAD_B} of {REPO}#8: no head event reached the lab",
        f"received {HEAD_B} on feature",
    ]
    assert reader.read == [HEAD_B]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_stale_commit_is_left_alone_and_read_once_across_reconciliations(lab: Callable[..., Run]) -> None:
    stale = NOW - reconciliation.FRESH_MS - 1
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: stale})
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == []
    assert reader.read == [HEAD_A]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []
    assert reader.read == [HEAD_A]
    assert run.lab.client.keys(f"{scheduler.RECONCILED}*") == []


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_commit_exactly_fresh_ms_old_is_taken_in(lab: Callable[..., Run]) -> None:
    boundary = NOW - reconciliation.FRESH_MS
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: boundary})
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_five_candidates_give_four_heads_now_most_recently_updated_first(lab: Callable[..., Run]) -> None:
    heads = [f"{number:040x}" for number in range(5)]
    pulls = [
        _pull(head, NOW - 1000 + number, number=number + 1, lane=f"feature-{number}")
        for number, head in enumerate(heads)
    ]
    commits = {head: NOW - 1000 for head in heads}
    reader = FakeReader({SLUG: pulls}, commits)
    plans = {head: plan({"lint": (unit(1),)}) for head in heads}
    run = lab(plans, reader, quiet_ms=10_000)
    actions = run.tick(NOW)
    taken = [line.split(" ")[1] for line in actions if line.startswith("reconciled")]
    assert taken == [heads[4], heads[3], heads[2], heads[1]]
    actions_again = run.tick(NOW + reconciliation.CADENCE_MS)
    taken_again = [line.split(" ")[1] for line in actions_again if line.startswith("reconciled")]
    assert taken_again == [heads[0]]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_no_listing_is_read_again_before_the_cadence_has_passed(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: []}, {})
    run = lab({}, reader, quiet_ms=0)
    run.tick(NOW)
    assert reader.listed == [SLUG]
    run.tick(NOW + reconciliation.CADENCE_MS - 1)
    assert reader.listed == [SLUG]
    run.tick(NOW + reconciliation.CADENCE_MS)
    assert reader.listed == [SLUG, SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_listing_that_fails_is_named_once_and_the_next_reconciliation_reads_again(lab: Callable[..., Run]) -> None:
    reader = FakeReader({}, {}, failing={SLUG: OSError("github is down")})
    run = lab({}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == [f"cannot list the open pull requests of {SLUG}: github is down"]
    assert reader.listed == [SLUG]
    reader.failing.clear()
    reader.pulls[SLUG] = [_pull(HEAD_A, NOW - 1000, number=7)]
    reader.commits[HEAD_A] = NOW - 1000
    actions = run.tick(NOW + reconciliation.CADENCE_MS)
    assert actions == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]
    assert reader.listed == [SLUG, SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_commit_read_that_raises_skips_only_that_head(lab: Callable[..., Run]) -> None:
    reader = FakeReader(
        {
            SLUG: [
                _pull(HEAD_A, NOW - 500, number=7, lane="feature-a"),
                _pull(HEAD_B, NOW - 1000, number=8, lane="feature-b"),
            ]
        },
        {HEAD_B: NOW - 1000},
        commit_failing={HEAD_A: OSError("github is down")},
    )
    run = lab({HEAD_B: plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    actions = run.tick(NOW)
    assert actions == [
        f"cannot read the commit {HEAD_A} of {REPO}: github is down",
        f"reconciled {HEAD_B} of {REPO}#8: no head event reached the lab",
        f"received {HEAD_B} on feature-b",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_an_untrusted_authors_head_is_listed_and_admitted_nothing(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7, author="stranger")]}, {HEAD_A: NOW - 1000})
    run = lab({}, reader, quiet_ms=10_000)
    actions = run.tick(NOW)
    assert actions == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"untrusted stranger head {HEAD_A}",
    ]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []
    assert reader.listed == [SLUG, SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_only_served_repositories_are_listed(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [], "other/repo": []}, {})
    run = lab({}, reader, served=frozenset({SLUG}), quiet_ms=0)
    run.tick(NOW)
    assert reader.listed == [SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_scheduler_with_no_reader_reconciles_nothing(lab: Callable[..., Run]) -> None:
    run = lab({}, None, quiet_ms=0)
    assert run.tick(NOW) == []


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_scheduler_with_no_served_set_lists_nothing(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = lab({}, reader, served=None, quiet_ms=0)
    assert run.tick(NOW) == []
    assert reader.listed == []


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_reconciled_head_the_scheduler_refuses_is_reconciled_once(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = _merging(lab({}, reader, quiet_ms=0))
    assert run.tick(NOW) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
        f"cannot expand {HEAD_A}: '{HEAD_A}'",
    ]
    assert run.lab.client.hgetall(scheduler.WAITING) == {}
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []
    assert reader.listed == [SLUG, SLUG]
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "failure")]


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_a_pull_request_head_known_only_by_a_failed_expansion_on_a_grade_ref_is_still_reconciled(
    lab: Callable[..., Run],
) -> None:
    reader = FakeReader({SLUG: []}, {HEAD_A: NOW})
    run = _merging(lab({}, reader, quiet_ms=0))
    run.push(HEAD_A, lane="engineer-1", event="notice", ref="refs/grade/t1")
    run.tick(NOW)
    reader.pulls[SLUG] = [_pull(HEAD_A, NOW)]
    actions = run.tick(NOW + reconciliation.CADENCE_MS)
    assert actions[0] == f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab"
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "failure")]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_rebuilt_scheduler_leaves_alone_a_head_an_earlier_one_reconciled(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = _merging(lab({}, reader, quiet_ms=0))
    run.tick(NOW)
    again = _restarted(run, reader)
    assert again.tick(NOW + 1000) == []
    assert reader.listed == [SLUG, SLUG]
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "failure")]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_reconciled_head_is_remembered_for_as_long_as_its_commit_can_stay_fresh(lab: Callable[..., Run]) -> None:
    reader = FakeReader(
        {SLUG: [_pull(HEAD_A, NOW - 1000), _pull(HEAD_B, NOW - 500, number=8, author="stranger")]},
        {HEAD_A: NOW - 1000, HEAD_B: NOW - 1000},
    )
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    run.tick(NOW)
    client = run.lab.client
    marks = [f"{scheduler.RECONCILED}{REPO}|{head}" for head in (HEAD_A, HEAD_B)]
    assert sorted(client.keys(f"{scheduler.RECONCILED}*")) == marks
    for mark in marks:
        assert client.get(mark) == str(NOW)
        assert reconciliation.FRESH_MS - 60_000 < client.pttl(mark) <= reconciliation.FRESH_MS


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_pass_that_stops_inside_the_intake_remembers_no_head(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = lab({}, reader, quiet_ms=10_000)

    def gone(*held: Any) -> str:
        raise OSError("the store is gone")

    with monkeypatch.context() as patched:
        patched.setattr(run.engine, "_hold", gone)
        with pytest.raises(OSError, match="the store is gone"):
            run.tick(NOW)
    assert run.lab.client.keys(f"{scheduler.RECONCILED}*") == []
    assert run.tick(NOW + reconciliation.CADENCE_MS) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_head_two_pull_requests_carry_is_taken_in_once(lab: Callable[..., Run]) -> None:
    pulls = [_pull(HEAD_A, NOW - 1000, number=7), _pull(HEAD_A, NOW - 500, number=8)]
    reader = FakeReader({SLUG: pulls}, {HEAD_A: NOW - 1000})
    run = lab({}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == [
        f"reconciled {HEAD_A} of {REPO}#8: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]
    assert reader.read == [HEAD_A]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_reconciled_heads_are_taken_in_ahead_of_the_inbox_heads_of_the_pass(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    run = lab({}, reader, quiet_ms=10_000)
    run.push(HEAD_B, lane="other", event="pull_request", action="opened")
    assert run.tick(NOW) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
        f"received {HEAD_B} on other",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_waiting_head_of_the_repository_hides_no_other_head(lab: Callable[..., Run]) -> None:
    run = lab({}, None, quiet_ms=10_000)
    run.push(HEAD_B, lane="other", event="pull_request", action="opened")
    run.tick(NOW)
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    again = _restarted(run, reader, quiet_ms=10_000)
    assert again.tick(NOW + 1000) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_waiting_head_of_another_repository_hides_no_head_of_this_one(lab: Callable[..., Run]) -> None:
    other = "/the-cloud-clockwork/other"
    run = lab({}, None, served=frozenset({SLUG, "the-cloud-clockwork/other"}), quiet_ms=10_000)
    elsewhere = HeadEvent("pull_request", other, HEAD_A, BASE, ACTOR, "opened")
    run.lab.inbox.pending.append(scheduler.Head(elsewhere, "feature", ""))
    run.tick(NOW)
    assert [json.loads(raw)["request"]["repo"] for raw in run.lab.client.hvals(scheduler.WAITING)] == [other]
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    again = _restarted(run, reader, quiet_ms=10_000)
    assert again.tick(NOW + 1000) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_commit_time_is_read_again_once_its_head_has_left_the_listing(lab: Callable[..., Run]) -> None:
    stale = NOW - reconciliation.FRESH_MS - 1
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: stale})
    run = lab({}, reader, quiet_ms=10_000)
    run.tick(NOW)
    reader.pulls[SLUG] = []
    run.tick(NOW + reconciliation.CADENCE_MS)
    reader.pulls[SLUG] = [_pull(HEAD_A, NOW + reconciliation.CADENCE_MS)]
    run.tick(NOW + 2 * reconciliation.CADENCE_MS)
    assert reader.read == [HEAD_A, HEAD_A]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_scheduler_built_with_no_ports_builds() -> None:
    client = fake_redis()
    engine = scheduler.Scheduler(client, None, None, None)  # pyright: ignore[reportArgumentType]
    assert (engine.client, engine.ports, engine.settings) == (client, None, None)


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_the_service_scheduler_lists_its_open_pull_requests_through_the_lab_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: list[str] = []

    def none_open(self: open_pulls.OpenPulls, repo: str) -> list[Mapping[str, Any]]:
        listed.append(repo)
        return []

    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({ACTOR}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "worker_pods", lambda environ: FakeKube())
    monkeypatch.setattr(open_pulls.OpenPulls, "__call__", none_open)
    monkeypatch.setattr(open_pulls.OpenPulls, "plants", lambda self, repo: {})
    monkeypatch.setattr(open_pulls.OpenPulls, "gates", lambda self, repo: [])
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: f"https://github.com/{SLUG}.git",
    }
    client = fake_redis()
    built = scheduler.build(environ, client, LocalObjects(tmp_path / "objects"), Consumer([]))
    reader = built.ports.open_pulls
    assert isinstance(reader, open_pulls.OpenPulls) and reader.auth is stale_heads.app
    assert built.tick(NOW) == []
    assert built.reconciliation.searching is not None
    assert built.reconciliation.searching.result(20) == ([], [])
    assert listed == [SLUG]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_a_reconciled_head_whose_webhook_event_arrives_afterwards_is_held_once(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000, number=7)]}, {HEAD_A: NOW - 1000})
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    run.tick(NOW)
    late = HeadEvent("pull_request", REPO, HEAD_A, BASE, ACTOR, "synchronize", lane="feature", pull_number=7)
    run.lab.inbox.pending.append(scheduler.Head(late, "feature", ""))
    actions = run.tick(NOW + 1000)
    assert actions == [f"holding {HEAD_A}"]
    assert len(run.lab.client.hgetall(scheduler.WAITING)) == 1


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_due_is_true_on_the_first_pass_and_at_the_cadence_boundary() -> None:
    assert reconciliation.due(None, 0) is True
    assert reconciliation.due(1000, 1000 + reconciliation.CADENCE_MS - 1) is False
    assert reconciliation.due(1000, 1000 + reconciliation.CADENCE_MS) is True


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_recent_orders_most_recently_updated_first_and_drops_the_rest() -> None:
    now = NOW
    inside = _pull(HEAD_A, now - reconciliation.RECENT_MS, number=1)
    outside = _pull(HEAD_B, now - reconciliation.RECENT_MS - 1, number=2)
    newer = _pull("c" * 40, now - 1000, number=3)
    assert reconciliation.recent([inside, outside, newer], now) == [newer, inside]


@pytest.mark.feature("lab-reconciles-open-heads-it-never-received")
def test_fresh_is_true_at_the_boundary_and_false_just_past_it() -> None:
    assert reconciliation.fresh(1000, 1000 + reconciliation.FRESH_MS) is True
    assert reconciliation.fresh(1000, 1000 + reconciliation.FRESH_MS + 1) is False


def _lost(head: str) -> list[str]:
    return [f"reconciled {head} of {GITHUB}: no head event reached the lab", f"received {head} on {head}"]


def _taken(actions: list[str]) -> list[str]:
    return [line.split(" ")[1] for line in actions if line.startswith("reconciled")]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_plant_push_whose_delivery_never_arrived_is_graded_once(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - 1000)
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, reader)
    run.cache(unit(1))
    assert run.tick(NOW)[:2] == _lost(HEAD_A)
    grade = run.grade(HEAD_A)
    assert (grade.repo, grade.base, grade.lane, grade.conclusion) == (GITHUB, BASE, HEAD_A, "success")
    for key in run.lab.client.keys(f"{scheduler.RECONCILED}*"):
        run.lab.client.delete(key)
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []
    late = HeadEvent("plant", GITHUB, HEAD_A, "", ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(late, HEAD_A))
    assert f"already graded {grade.run}" in run.tick(NOW + reconciliation.CADENCE_MS + 1000)
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "success")]
    assert reader.read == []


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_waiting_plant_is_left_alone_and_its_late_delivery_keeps_the_one_entry(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - 1000)
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=1_000_000)
    assert run.tick(NOW) == _lost(HEAD_A)
    run.lab.inbox.pending.append(scheduler.Head(HeadEvent("plant", GITHUB, HEAD_A, "", ACTOR, "pushed"), HEAD_A))
    assert run.tick(NOW + reconciliation.CADENCE_MS) == [f"holding {HEAD_A}"]
    assert len(run.lab.client.hgetall(scheduler.WAITING)) == 1


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_an_untrusted_plant_push_is_refused_and_one_older_than_a_day_is_left_alone(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - reconciliation.FRESH_MS, actor="stranger")
    reader.plant(HEAD_B, NOW - reconciliation.FRESH_MS - 1)
    run = lab({}, reader)
    assert run.tick(NOW) == [_lost(HEAD_A)[0], f"untrusted stranger head {HEAD_A}"]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []
    assert reader.asked == [HEAD_A, HEAD_B]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_pass_reads_a_bounded_number_of_pushes_and_the_next_pass_reads_the_rest(lab: Callable[..., Run]) -> None:
    heads = [f"{number:040x}" for number in range(reconciliation.PLANT_READS + 1)]
    reader = FakeReader()
    for head in heads:
        reader.plant(head, NOW - reconciliation.FRESH_MS - 1)
    reader.plant(heads[-1], NOW - 1000)
    run = lab({heads[-1]: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == []
    assert reader.asked == heads[:-1]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == _lost(heads[-1])
    assert reader.asked == heads


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_push_read_that_fails_ends_the_reads_of_its_pass_and_is_read_last_next(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - 1000)
    reader.plant(HEAD_B, NOW - 1000)
    del reader.pushes[HEAD_A]
    run = lab({HEAD_B: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    refused = f"cannot read the push of {HEAD_A} to {PLANT_PREFIX}{HEAD_A} of {SLUG}: github is down"
    assert run.tick(NOW) == [refused]
    assert reader.asked == [HEAD_A]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == [refused, *_lost(HEAD_B)]
    assert reader.asked == [HEAD_A, HEAD_B, HEAD_A]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_plant_listing_that_fails_is_named_and_keeps_the_pushes_already_read(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - reconciliation.FRESH_MS - 1)
    run = lab({}, reader)
    run.tick(NOW)
    reader.plants_failing.append(OSError("github is down"))
    named = f"cannot list the plant branches of {SLUG}: github is down"
    assert run.tick(NOW + reconciliation.CADENCE_MS) == [named]
    assert run.tick(NOW + 2 * reconciliation.CADENCE_MS) == []
    assert reader.asked == [HEAD_A]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_plants_are_taken_in_newest_first_beside_a_full_set_of_pull_requests(lab: Callable[..., Run]) -> None:
    pulls = [f"{number:040x}" for number in range(reconciliation.PER_PASS)]
    plants = [f"{number:040x}" for number in range(100, 100 + reconciliation.PER_PASS + 1)]
    listed = [_pull(head, NOW - 1000, number=at + 1, lane=f"feature-{at}") for at, head in enumerate(pulls)]
    reader = FakeReader({SLUG: listed}, {head: NOW - 1000 for head in pulls})
    for at, head in enumerate(plants):
        reader.plant(head, NOW - 1000 + at)
    run = lab({head: pull_plan({"lint": (unit(1),)}) for head in plants}, reader, quiet_ms=1_000_000)
    assert _taken(run.tick(NOW)) == [*pulls, *reversed(plants[1:])]
    assert _taken(run.tick(NOW + reconciliation.CADENCE_MS)) == [plants[0]]


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_plant_head_a_pull_request_carries_is_taken_in_once(lab: Callable[..., Run]) -> None:
    reader = FakeReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})
    reader.plant(HEAD_A, NOW - 1000)
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    assert _taken(run.tick(NOW)) == [HEAD_A]
    assert len(run.lab.client.hgetall(scheduler.WAITING)) == 1


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_head_two_plant_branches_carry_is_taken_in_once(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - 1000)
    reader.tips[f"{PLANT_PREFIX}twin"] = HEAD_A
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})}, reader, quiet_ms=10_000)
    assert run.tick(NOW) == _lost(HEAD_A)


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_a_plant_whose_base_cannot_be_resolved_is_tried_again(lab: Callable[..., Run]) -> None:
    reader = FakeReader()
    reader.plant(HEAD_A, NOW - 1000)
    run = lab({}, reader, quiet_ms=10_000)
    bases = Bases({})
    run.engine.ports = replace(run.engine.ports, expander=bases)
    first = run.tick(NOW)
    assert first[0] == _lost(HEAD_A)[0]
    assert first[1].startswith(f"cannot resolve the dev merge base of plant head {HEAD_A}")
    bases.plans[HEAD_A] = pull_plan({"lint": (unit(1),)})
    assert run.tick(NOW + reconciliation.CADENCE_MS) == _lost(HEAD_A)
