import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_lab import checks, gate_runs, head_bases, head_order, scheduler, webhooks
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchRefused, FetchUnanswered
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import HeadEvent
from scripts.dep_manifest import _git
from scripts.events import bus
from scripts.github_app import GitAuthRefused
from tests.ci_lab.test_promotion_gate import APP, Engine, Origin
from tests.ci_lab.test_promotion_gate import engine as engine
from tests.ci_lab.test_scheduler import DELIVERY, HEAD_A, Consumer, Delivery, _commit
from tests.ci_lab.test_scheduler import origin as origin
from tests.ci_lab.test_scheduler_intake import Pages

REPO = "https://github.com/acme/widgets"
LISTED = json.dumps({"lab": {**DELIVERY["lab"], "authoritative": ["lint"]}})
ROOT = Path(__file__).resolve().parents[2]


def recorded(repo: str = REPO, **changes: Any) -> Delivery:
    """Return the bus delivery the receiver records for a completed check of the gate run."""
    run = {
        "name": "lab-authority",
        "head_sha": HEAD_A,
        "conclusion": "success",
        "app": {"slug": "github-actions"},
        "output": {"summary": None},
        **changes,
    }
    payload = {
        "action": "completed",
        "repository": {"html_url": repo},
        "sender": {"login": APP},
        "check_run": run,
    }
    [event] = webhooks.head_events("check_run", payload)
    return Delivery(webhooks.envelope(event))


def gate(repo: Path, head: str, actor: str = APP) -> scheduler.Head:
    return scheduler.Head(HeadEvent(webhooks.GATE, f"file://{repo}", head, "", actor, "completed"), f"gate/{head}")


def promote(repo: Path, message: str) -> None:
    """Point main at a commit with the message, as a promotion leaves it."""
    main = _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", "dev^{tree}", "-m", message)
    _git(repo, "update-ref", "refs/heads/main", main.strip())


def released(repo: Path) -> tuple[str, str]:
    """Return the promoted revision main names and a dev head two pushes after it."""
    promoted = _commit(repo, {"delivery.yaml": LISTED})
    promote(repo, f"Promote green dev to main (#1)\n\nGraded dev revision: {promoted}\n\nTests: link")
    _commit(repo, {"src/a.py": "a = 3\n"})
    return promoted, _commit(repo, {"src/a.py": "a = 4\n"})


@pytest.mark.feature("lab-gate-head-grade")
def test_the_inbox_reads_the_passed_authority_check_as_a_gate_head_and_still_observes_it() -> None:
    delivery = recorded()
    seen: list[Mapping[str, Any]] = []
    inbox = scheduler.BusInbox(Consumer([delivery]), observe=seen.append)
    assert inbox.heads() == [scheduler.Head(HeadEvent("gate", REPO, HEAD_A, "", APP, "completed"), f"gate/{HEAD_A}")]
    assert seen == [delivery.event.data]
    assert not delivery.acked
    inbox.confirm()
    assert delivery.acked


@dataclass
class Redelivering:
    """A consumer that hands out every delivery neither acknowledged nor terminated again."""

    deliveries: list[Delivery]
    created: int | None = None

    def fetch(self, batch: int, timeout_ms: int) -> list[bus.Delivery]:
        return [delivery for delivery in self.deliveries if not (delivery.acked or delivery.termed)]


def reading(engine: Engine, consumer: Redelivering) -> scheduler.Scheduler:
    """Return a scheduler started on the engine's store that reads its heads from the consumer."""
    lab, _ = engine.start()
    lab.ports = replace(lab.ports, inbox=scheduler.BusInbox(consumer))
    return lab


@pytest.mark.feature("lab-gate-head-grade")
def test_a_full_gate_posts_its_first_check_in_the_pass_that_takes_its_head_in(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    consumer = Redelivering([recorded(f"file://{repo}", head_sha=head)])
    lab = reading(engine, consumer)
    lab.tick(1000)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base, grade.started_ms) == (head, promoted, 1000)
    assert engine.client.hgetall(scheduler.WAITING) == {}
    assert engine.poster.posts
    assert all(delivery.acked for delivery in consumer.deliveries)


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(("step", "stored"), [("_hold", 0), ("confirm", 1)])
def test_a_scheduler_that_ends_before_it_stores_a_gate_head_leaves_the_event_to_its_successor(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, step: str, stored: int
) -> None:
    repo = origin[0]
    _, head = released(repo)
    delivery = recorded(f"file://{repo}", head_sha=head)
    consumer = Redelivering([delivery])

    def ended(*_: object) -> str:
        raise KeyboardInterrupt

    replaced = reading(engine, consumer)
    monkeypatch.setattr(replaced.ports.inbox if stored else replaced, step, ended)
    with pytest.raises(KeyboardInterrupt):
        replaced.tick(1000)
    assert (engine.client.hlen(scheduler.WAITING), delivery.acked) == (stored, False)
    successor = reading(engine, consumer)
    successor.tick(2000)
    [run] = engine.runs()
    grade = successor.grade(run)
    assert grade is not None
    assert (grade.head, delivery.acked) == (head, True)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_gate_event_that_comes_twice_makes_one_waiting_entry_and_one_grade(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    _, head = released(repo)
    engine.quiet_ms = 500
    consumer = Redelivering([recorded(f"file://{repo}", head_sha=head) for _ in range(2)])
    lab = reading(engine, consumer)
    lab.tick(1000)
    assert engine.client.hgetall(scheduler.WAITING) == {}
    lab.tick(2000)
    consumer.deliveries.append(recorded(f"file://{repo}", head_sha=head))
    assert any(line.startswith("already graded ") for line in lab.tick(3000))
    assert len(engine.runs()) == 1
    assert engine.client.hgetall(scheduler.WAITING) == {}
    assert all(delivery.acked for delivery in consumer.deliveries)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_gate_head_stays_unacknowledged_when_a_later_fetch_fails() -> None:
    delivery = recorded()
    with pytest.raises(RuntimeError, match="later fetch failed"):
        scheduler.BusInbox(Pages([delivery], fail_after=1), batch=1).heads()
    assert not delivery.acked


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    "changes",
    [{"name": "lab-verdict"}, {"conclusion": "cancelled"}, {"app": {"slug": "another-app"}}],
    ids=["another-job", "not-passed", "another-app"],
)
def test_any_other_completed_check_asks_for_no_gate_grade(changes: dict[str, Any]) -> None:
    delivery = recorded(**changes)
    assert scheduler.BusInbox(Consumer([delivery])).heads() == []
    assert delivery.acked


RUN_LINK = "https://github.com/acme/widgets/actions/runs/71/job/9"
PICKED = "b" * 40


@dataclass
class Titled:
    """GitHub's Actions API of one repository, which answers a run read or raises."""

    run: dict[str, Any]
    error: Exception | None = None

    def json(self, path: str) -> dict[str, Any]:
        assert path == "actions/runs/71"
        if self.error:
            raise self.error
        return self.run


def titled(monkeypatch: pytest.MonkeyPatch, github: Titled) -> list[str]:
    """Answer every run read of the lab from github and return the repositories it is opened for."""
    opened: list[str] = []

    def actions(repo: str) -> Titled:
        opened.append(repo)
        return github

    monkeypatch.setattr(gate_runs, "Actions", actions)
    return opened


@pytest.mark.feature("lab-gate-grades-named-commit")
@pytest.mark.parametrize(
    ("event", "title", "head", "base"),
    [
        ("workflow_dispatch", f"Tests of {PICKED} since {'c' * 40}", PICKED, "c" * 40),
        ("workflow_dispatch", f"Tests since {'c' * 40}", HEAD_A, "c" * 40),
        ("workflow_dispatch", f"Tests of {PICKED[:39]} since {'c' * 40}", HEAD_A, ""),
        ("workflow_dispatch", f"Tests of {PICKED} since {'c' * 39}", PICKED, ""),
        ("pull_request", f"Tests of {PICKED} since {'c' * 40}", HEAD_A, ""),
    ],
    ids=["names-a-commit", "names-none", "names-no-full-commit", "names-no-full-base", "pull-request-title"],
)
def test_the_lab_grades_the_commit_the_title_of_a_gate_run_names(
    monkeypatch: pytest.MonkeyPatch, event: str, title: str, head: str, base: str
) -> None:
    opened = titled(monkeypatch, Titled({"event": event, "display_title": title, "head_sha": HEAD_A}))
    delivery = recorded(details_url=RUN_LINK)
    [found] = scheduler.BusInbox(Consumer([delivery])).heads()
    assert found == scheduler.Head(
        HeadEvent("gate", REPO, head, base, APP, "completed"), f"gate/{head}", "", delivery.event.time
    )
    assert opened == ["acme/widgets"]


@pytest.mark.feature("lab-gate-grades-named-commit")
def test_a_gate_run_github_does_not_answer_for_is_read_again_and_never_graded_on_its_own_commit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    github = Titled({"event": "workflow_dispatch", "display_title": f"Tests of {PICKED} since {'c' * 40}"})
    github.error = FetchUnanswered("GET actions/runs/71 answered 502")
    titled(monkeypatch, github)
    delivery = recorded(details_url=RUN_LINK)
    inbox = scheduler.BusInbox(Redelivering([delivery]), batch=2)
    assert inbox.heads() == []
    inbox.confirm()
    assert (delivery.acked, delivery.termed) == (False, False)
    assert "GET actions/runs/71 answered 502" in caplog.text
    github.error = None
    assert [head.event.head for head in inbox.heads()] == [PICKED]
    inbox.confirm()
    assert delivery.acked


@pytest.mark.feature("lab-gate-grades-named-commit")
def test_a_gate_run_github_refuses_to_show_gets_no_grade(monkeypatch: pytest.MonkeyPatch) -> None:
    titled(monkeypatch, Titled({}, FetchRefused("GET actions/runs/71 answered 404")))
    delivery = recorded(details_url=RUN_LINK)
    assert scheduler.BusInbox(Consumer([delivery])).heads() == []
    assert delivery.termed


@pytest.mark.feature("lab-gate-grades-named-commit")
def test_a_check_that_asks_for_no_gate_grade_reads_no_run(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = titled(monkeypatch, Titled({}))
    assert scheduler.BusInbox(Consumer([recorded(name="lint", details_url=RUN_LINK)])).heads() == []
    assert opened == []


ON_DEV: dict[str, Any] = {"details_url": RUN_LINK, "check_suite": {"head_branch": "dev"}}


@pytest.mark.feature("lab-reads-graded-commit")
@pytest.mark.parametrize(
    ("event", "title", "head"),
    [
        ("workflow_dispatch", f"Tests of {PICKED} since {'c' * 40}", PICKED),
        ("workflow_dispatch", f"Tests since {'c' * 40}", HEAD_A),
        ("push", f"Tests of {PICKED} since {'c' * 40}", HEAD_A),
    ],
    ids=["names-a-commit", "names-none", "push-title"],
)
def test_the_shadow_recorder_sees_the_checks_of_a_gate_run_on_the_commit_it_graded(
    monkeypatch: pytest.MonkeyPatch, event: str, title: str, head: str
) -> None:
    opened = titled(monkeypatch, Titled({"event": event, "display_title": title, "head_sha": HEAD_A}))
    seen: list[Mapping[str, Any]] = []
    deliveries = [recorded(name=name, **ON_DEV) for name in ("lint", "type-gate")]
    assert scheduler.BusInbox(Consumer([*deliveries]), observe=seen.append).heads() == []
    assert [(check["check_run"]["name"], check["check_run"]["head_sha"]) for check in seen] == [
        ("lint", head),
        ("type-gate", head),
    ]
    assert opened == ["acme/widgets"]
    assert all(delivery.acked for delivery in deliveries)


@pytest.mark.feature("lab-reads-graded-commit")
def test_the_checks_of_a_gate_run_github_does_not_answer_for_ask_once_a_pass_and_are_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github = Titled({"event": "workflow_dispatch", "display_title": f"Tests of {PICKED} since {'c' * 40}"})
    github.error = FetchUnanswered("GET actions/runs/71 answered 502")
    opened = titled(monkeypatch, github)
    seen: list[Mapping[str, Any]] = []
    deliveries = [recorded(name=name, **ON_DEV) for name in ("lint", "type-gate")]
    inbox = scheduler.BusInbox(Redelivering(deliveries), batch=3, observe=seen.append)
    assert inbox.heads() == []
    assert (seen, opened, [delivery.acked for delivery in deliveries]) == ([], ["acme/widgets"], [False, False])
    github.error = None
    assert inbox.heads() == []
    assert [check["check_run"]["head_sha"] for check in seen] == [PICKED, PICKED]
    assert all(delivery.acked for delivery in deliveries)


@pytest.mark.feature("lab-gate-head-grade")
def test_the_authority_job_runs_on_a_gate_run_of_dev_under_the_name_the_lab_reads() -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"][webhooks.GATE_JOB]
    assert "name" not in job
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'" in job["if"]


@pytest.mark.feature("lab-gate-head-grade")
def test_a_gate_head_grades_against_the_promoted_revision_under_the_authoritative_names(
    engine: Engine, origin: Origin
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base, grade.grader) == (head, promoted, promoted)
    assert (grade.tier, grade.gates["mutation"]) == (Priority.PULL_REQUEST, [])
    names = {checks.name(name, shadow) for _, name, _, _, _, shadow in engine.poster.posts}
    assert {"lab/lint", "lab-shadow/required"} <= names
    summaries = {output.summary for _, name, _, _, output, _ in engine.poster.posts if name == "lint"}
    assert summaries == {f"1 units of lint on {head} against {promoted}"}


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(("event", "number"), [("pull_request", 7), ("notice", 0)])
def test_a_gate_head_starts_beside_a_waiting_pull_request_or_notice_of_the_same_head(
    engine: Engine, origin: Origin, event: str, number: int
) -> None:
    repo, base, _ = origin
    _, head = released(repo)
    engine.quiet_ms = 500
    lab, inbox = engine.start()
    other = HeadEvent(event, f"file://{repo}", head, base, APP, "pushed", pull_number=number)
    inbox.pending += [scheduler.Head(other, head), gate(repo, head), scheduler.Head(other, head)]
    assert f"received {head} on gate/{head}" in lab.tick(1000)
    held = [json.loads(raw)["request"] for raw in engine.client.hvals(scheduler.WAITING)]
    assert [request["gate"] for request in held] == [False]
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert grade.lane == f"gate/{head}"


@pytest.mark.feature("lab-gate-head-grade")
def test_a_scheduler_restarted_after_intake_keeps_the_same_gate_grade(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    [started] = engine.runs()
    again, _ = engine.start()
    again.tick(2000)
    [run] = engine.runs()
    assert run == started
    grade = again.grade(run)
    assert grade is not None
    assert (grade.base, grade.gates["mutation"]) == (promoted, [])


@pytest.mark.feature("lab-gate-head-grade")
def test_a_restart_keeps_a_gate_grade_whose_head_is_no_open_pull_request(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    _, head = released(repo)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    [run] = engine.runs()
    again, _ = engine.start()

    def nothing_wanted(repo: str, looked: frozenset[str]) -> frozenset[str]:
        return frozenset()

    again.ports = replace(again.ports, wanted=nothing_wanted)
    again.tick(2000)
    assert run in engine.client.smembers(scheduler.LIVE)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_head_dev_does_not_reach_and_the_promoted_revision_get_no_gate_grade(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    _git(repo, "checkout", "-q", "-b", "feature")
    stray = _commit(repo, {"src/a.py": "a = 5\n"})
    _git(repo, "checkout", "-q", "dev")
    lab, inbox = engine.start()
    inbox.pending += [gate(repo, stray), gate(repo, promoted), gate(repo, head, "stranger")]
    actions = lab.tick(1000)
    refused = "cannot resolve the promoted base of gate head {0}: {0} is no dev head after the promoted revision {1}"
    assert {refused.format(sha, promoted) for sha in (stray, promoted)} <= set(actions)
    assert f"untrusted stranger head {head}" in actions
    assert engine.runs() == []


@pytest.mark.feature("lab-gate-head-grade")
def test_a_main_that_names_no_graded_revision_or_is_missing_grades_no_gate_head(engine: Engine, origin: Origin) -> None:
    repo = origin[0]
    _, head = released(repo)
    promote(repo, "Some other commit")
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    refused = f"cannot resolve the promoted base of gate head {head}: "
    assert f"{refused}main names no graded dev revision" in lab.tick(1000)
    _git(repo, "update-ref", "-d", "refs/heads/main")
    inbox.pending.append(gate(repo, head))
    assert [line for line in lab.tick(2000) if line.startswith(f"{refused}Command ")]
    assert engine.runs() == []


@pytest.mark.feature("lab-gate-head-grade")
def test_the_promoted_revision_is_the_whole_line_a_promotion_names_and_nothing_else() -> None:
    assert head_bases.promoted(f"Promote green dev\n\nGraded dev revision: {HEAD_A}\nMore") == HEAD_A
    with pytest.raises(ValueError, match="^main names no graded dev revision$"):
        head_bases.promoted(f"Graded dev revision: {HEAD_A[:39]}")


def dispatched(monkeypatch: pytest.MonkeyPatch, repo: Path, head: str, base: str) -> Redelivering:
    """Return the event of a gate run whose title names the head and the base, as the bus hands it out."""
    title = f"Tests of {head} since {base}"
    titled(monkeypatch, Titled({"event": "workflow_dispatch", "display_title": title, "head_sha": HEAD_A}))
    return Redelivering([recorded(f"file://{repo}", details_url=RUN_LINK)])


def moved_on(repo: Path, head: str) -> str:
    """Promote the dev commit before the head to main and return it."""
    newer = _git(repo, "rev-parse", f"{head}~1").strip()
    promote(repo, f"Promote green dev to main (#2)\n\nGraded dev revision: {newer}")
    return newer


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("named", [True, False], ids=["full-commit", "branch-name"])
def test_a_promotion_between_dispatch_and_start_leaves_a_gate_head_the_base_its_run_names(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    consumer = dispatched(monkeypatch, repo, head, promoted if named else "origin/dev")
    newer = moved_on(repo, head)
    lab = reading(engine, consumer)
    lab.tick(1000)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    base = promoted if named else newer
    assert (grade.head, grade.base, grade.grader) == (head, base, base)
    summaries = {output.summary for _, name, _, _, output, _ in engine.poster.posts if name == "lint"}
    assert summaries == {f"1 units of lint on {head} against {base}"}


@pytest.mark.feature("lab-gate-head-grade")
def test_a_gate_head_keeps_the_base_its_run_names_through_an_unread_base_and_a_restart(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    consumer = dispatched(monkeypatch, repo, head, promoted)
    moved_on(repo, head)
    failing(monkeypatch, subprocess.TimeoutExpired("git fetch", 60), 1)
    reading(engine, consumer).tick(1000)
    assert engine.client.hlen(scheduler.WAITING) == 1
    successor = reading(engine, consumer)
    successor.tick(1600)
    [run] = engine.runs()
    grade = successor.grade(run)
    assert grade is not None
    assert (grade.head, grade.base) == (head, promoted)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_regrade_of_the_lab_leaves_the_base_a_waiting_gate_names(engine: Engine) -> None:
    lab, _ = engine.start()
    gated = replace(REQUEST, gate=True, named_base=NAMED)
    lab.hold(gated, "gate", "", 1000)
    lab.hold(replace(gated, named_base="", bypass_negative=True), "gate", "", 1100)
    [held] = [json.loads(raw)["request"] for raw in engine.client.hvals(scheduler.WAITING)]
    assert (held["named_base"], held["bypass_negative"]) == (NAMED, False)


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("named", [True, False], ids=["full-commit", "branch-name"])
def test_a_second_gate_of_a_waiting_head_replaces_the_base_the_first_one_named(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    failing(monkeypatch, subprocess.TimeoutExpired("git fetch", 60), 1)
    reading(engine, dispatched(monkeypatch, repo, head, promoted)).tick(1000)
    assert engine.client.hlen(scheduler.WAITING) == 1
    newer = moved_on(repo, head)
    lab = reading(engine, dispatched(monkeypatch, repo, head, newer if named else "origin/dev"))
    lab.tick(1200)
    assert engine.client.hgetall(scheduler.WAITING) == {}
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base) == (head, newer)


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("own", [True, False], ids=["the-head", "no-ancestor"])
def test_a_gate_run_that_names_a_base_its_head_does_not_follow_gets_no_grade(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    repo = origin[0]
    _, head = released(repo)
    _git(repo, "checkout", "-q", "-b", "feature")
    stray = _commit(repo, {"src/a.py": "a = 5\n"})
    _git(repo, "checkout", "-q", "dev")
    base = head if own else stray
    lab = reading(engine, dispatched(monkeypatch, repo, head, base))
    reason = f"{head} is no dev head after the promoted revision {base}"
    assert f"cannot resolve the promoted base of gate head {head}: {reason}" in lab.tick(1000)
    assert engine.runs() == []


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    "error",
    [GitAuthRefused("no token"), subprocess.TimeoutExpired("git fetch", 60)],
    ids=["refused-token", "git-timeout"],
)
def test_a_gate_base_git_cannot_read_is_named_and_the_pass_takes_the_other_heads(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    repo, base, _ = origin
    _, head = released(repo)

    def refuse(self: scheduler.MirrorExpander, repo: str, head: str, named: str) -> str:
        raise error

    monkeypatch.setattr(scheduler.MirrorExpander, "gate_base", refuse)
    lab, inbox = engine.start()
    pull = HeadEvent("pull_request", f"file://{repo}", head, base, APP, "pushed", pull_number=7)
    inbox.pending += [gate(repo, head), scheduler.Head(pull, "lane")]
    actions = lab.tick(1000)
    assert f"cannot resolve the promoted base of gate head {head}: {error}" in actions
    assert f"received {head} on lane" in actions


UNREAD = [
    GitAuthRefused("no token"),
    subprocess.TimeoutExpired("git fetch", 60),
    subprocess.CalledProcessError(128, ["git", "ls-remote"]),
]


def failing(monkeypatch: pytest.MonkeyPatch, error: Exception, times: int) -> list[str]:
    """Make the first reads of a gate base fail with the error and return the heads asked for."""
    asked: list[str] = []
    answer = scheduler.MirrorExpander.gate_base

    def read(self: scheduler.MirrorExpander, repo: str, head: str, named: str) -> str:
        asked.append(head)
        if len(asked) <= times:
            raise error
        return answer(self, repo, head, named)

    monkeypatch.setattr(scheduler.MirrorExpander, "gate_base", read)
    return asked


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("error", UNREAD, ids=["refused-token", "git-timeout", "git-failed"])
def test_a_gate_whose_base_read_fails_once_stays_waiting_and_is_graded_by_the_next_try(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    repo = origin[0]
    promoted, head = released(repo)
    engine.quiet_ms = 500
    asked = failing(monkeypatch, error, 1)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    assert engine.client.hlen(scheduler.WAITING) == 1
    lab.tick(1600)
    [run] = engine.runs()
    grade = lab.grade(run)
    assert grade is not None
    assert (grade.head, grade.base) == (head, promoted)
    assert engine.client.hgetall(scheduler.WAITING) == {}
    assert asked == [head, head]


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("error", UNREAD, ids=["refused-token", "git-timeout", "git-failed"])
def test_a_gate_whose_base_is_never_read_is_refused_at_the_limit_with_the_reason(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    repo = origin[0]
    _, head = released(repo)
    engine.quiet_ms = 500
    asked = failing(monkeypatch, error, 1000)
    lab, inbox = engine.start()
    inbox.pending.append(gate(repo, head))
    lab.tick(1000)
    for number in range(1, scheduler.UNANSWERED_FETCHES):
        lab.tick(1000 + 600 * number)
        assert engine.client.hlen(scheduler.WAITING) == 1
    actions = lab.tick(1000 + 600 * scheduler.UNANSWERED_FETCHES)
    assert engine.client.hgetall(scheduler.WAITING) == {}
    assert len(asked) == 1 + scheduler.UNANSWERED_FETCHES
    [refused] = [line for line in actions if line.startswith(f"cannot expand {head}")]
    assert f"cannot resolve the promoted base of gate head {head}: {error}" in refused
    assert engine.runs() == []


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    ("event", "action", "step", "waiting"),
    [
        ("push", "pushed", "_hold", 1),
        ("merge_group", "checks_requested", "_hold", 1),
        ("pull_request", "closed", "_close", 0),
    ],
    ids=["push", "merge-group", "closed"],
)
def test_a_scheduler_that_ends_before_it_stores_or_closes_a_head_leaves_the_event_to_its_successor(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch, event: str, action: str, step: str, waiting: int
) -> None:
    repo, base, _ = origin
    _, head = released(repo)
    engine.quiet_ms = 10_000
    delivery = Delivery(webhooks.envelope(HeadEvent(event, f"file://{repo}", head, base, APP, action, "dev")))
    consumer = Redelivering([delivery])

    def ended(*_: object) -> str:
        raise KeyboardInterrupt

    replaced = reading(engine, consumer)
    monkeypatch.setattr(replaced, step, ended)
    with pytest.raises(KeyboardInterrupt):
        replaced.tick(1000)
    assert not delivery.acked
    reading(engine, consumer).tick(2000)
    assert (engine.client.hlen(scheduler.WAITING), delivery.acked) == (waiting, True)


@pytest.mark.feature("lab-gate-head-grade")
def test_a_plant_head_refused_its_token_holds_no_other_head_and_is_taken_in_later(
    engine: Engine, origin: Origin, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, planted = origin
    _, head = released(repo)
    engine.quiet_ms = 10_000

    def refuse(self: scheduler.MirrorExpander, repo: str, head: str) -> str:
        raise GitAuthRefused("no token")

    monkeypatch.setattr(scheduler.MirrorExpander, "merge_base", refuse)
    lab, inbox = engine.start()
    plant = scheduler.Head(HeadEvent(webhooks.PLANT, f"file://{repo}", planted, "", APP, "pushed"), "plant-lane")
    pull = HeadEvent("pull_request", f"file://{repo}", head, base, APP, "pushed", pull_number=7)
    inbox.pending += [plant, scheduler.Head(pull, "lane")]
    actions = lab.tick(1000)
    assert f"cannot resolve the dev merge base of plant head {planted}: no token" in actions
    assert f"received {head} on lane" in actions
    monkeypatch.setattr(scheduler.MirrorExpander, "merge_base", lambda self, repo, head: base)
    inbox.pending.append(plant)
    assert f"received {planted} on plant-lane" in lab.tick(2000)


NAMED, MERGE_BASE, GATE_BASE = "b" * 40, "c" * 40, "d" * 40
GIT = ["git", "show", "main"]
REQUEST = GradeRequest(REPO, HEAD_A, NAMED, Priority.PULL_REQUEST, APP, False)


class Bases:
    """Answers each lookup with its own revision, or raises the given error, and records what was asked."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.asked: list[tuple[str, str, str]] = []

    def _answer(self, kind: str, repo: str, head: str, base: str) -> str:
        self.asked.append((kind, repo, head))
        if self.error:
            raise self.error
        return base

    def merge_base(self, repo: str, head: str) -> str:
        return self._answer("merge", repo, head, MERGE_BASE)

    def gate_base(self, repo: str, head: str, named: str) -> str:
        return self._answer("gate", repo, head, named or GATE_BASE)


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    ("asking", "base", "asked"),
    [
        (replace(REQUEST, plant=True), MERGE_BASE, [("merge", REPO, HEAD_A)]),
        (replace(REQUEST, gate=True), GATE_BASE, [("gate", REPO, HEAD_A)]),
        (replace(REQUEST, gate=True, named_base=NAMED), NAMED, [("gate", REPO, HEAD_A)]),
        (REQUEST, NAMED, []),
    ],
    ids=["plant", "gate", "gate-named-by-its-run", "named-by-its-event"],
)
def test_each_head_takes_the_base_of_its_own_kind(
    asking: GradeRequest, base: str, asked: list[tuple[str, str, str]]
) -> None:
    bases = Bases()
    actions: list[str] = []
    assert head_bases.resolved(asking, bases, actions) == replace(asking, base=base)
    assert (bases.asked, actions) == (asked, [])


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    ("kind", "error", "action"),
    [
        (
            "plant",
            subprocess.CalledProcessError(128, GIT, stderr=b"fatal: bad object"),
            f"cannot resolve the dev merge base of plant head {HEAD_A}: "
            f"Command '{GIT}' returned non-zero exit status 128.: fatal: bad object",
        ),
        (
            "plant",
            subprocess.TimeoutExpired(GIT, 60),
            f"cannot resolve the dev merge base of plant head {HEAD_A}: Command '{GIT}' timed out after 60 seconds",
        ),
        (
            "plant",
            GitAuthRefused("no token"),
            f"cannot resolve the dev merge base of plant head {HEAD_A}: no token",
        ),
        (
            "gate",
            subprocess.TimeoutExpired(GIT, 60),
            f"cannot resolve the promoted base of gate head {HEAD_A}: Command '{GIT}' timed out after 60 seconds",
        ),
        (
            "gate",
            ValueError("main names no graded dev revision"),
            f"cannot resolve the promoted base of gate head {HEAD_A}: main names no graded dev revision",
        ),
    ],
    ids=["plant-git-failed", "plant-timed-out", "plant-refused-token", "gate-timed-out", "gate-unnamed"],
)
def test_a_head_whose_base_cannot_be_read_is_named_and_grades_nothing(kind: str, error: Exception, action: str) -> None:
    actions = ["earlier"]
    asking = replace(REQUEST, plant=kind == "plant", gate=kind == "gate")
    held = kind == "gate" and isinstance(error, subprocess.TimeoutExpired)
    assert head_bases.resolved(asking, Bases(error), actions) == (replace(asking, base="") if held else None)
    assert actions == ["earlier", action]


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("fault", ["", "pushed base kept", "every head promoted", "every verdict", "no verdict"])
def test_the_registered_check_fails_once_a_gate_head_or_its_verdict_takes_another_base(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.ci_lab import shadow_report
    from scripts.feature_checks import gate_head_base
    from scripts.swarm import fresh_proof

    if fault == "pushed base kept":
        monkeypatch.setattr(head_bases, "resolved", lambda request, bases, actions: request)
    if fault == "every head promoted":
        promoted = gate_head_base.PROMOTED
        monkeypatch.setattr(head_bases, "resolved", lambda request, bases, actions: replace(request, base=promoted))
    if fault.endswith("verdict"):
        monkeypatch.setattr(shadow_report, "gate_checks", lambda run: lambda check: fault == "every verdict")
    assert gate_head_base.matched() is not bool(fault)
    assert fresh_proof.CHECKS["lab-gate-head-base"] is gate_head_base.matched


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("fault", ["", "title unread", "base of main", "base of the event"])
def test_the_registered_check_fails_once_a_gate_head_takes_another_base_than_its_run_names(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import gate_head_base
    from scripts.swarm import fresh_proof

    answer = scheduler.MirrorExpander.gate_base
    if fault == "title unread":
        monkeypatch.setattr(gate_runs, "named_base", lambda run: "")
    if fault == "base of main":
        monkeypatch.setattr(
            scheduler.MirrorExpander, "gate_base", lambda self, repo, head, named: answer(self, repo, head, "")
        )
    if fault == "base of the event":
        monkeypatch.setattr(head_bases, "resolved", lambda request, bases, actions: request)
    assert gate_head_base.followed() is not bool(fault)
    assert fresh_proof.CHECKS["lab-gate-named-base"] is gate_head_base.followed


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize("fault", ["", "confirmed at the read", "never confirmed"])
def test_the_registered_check_fails_once_a_gate_event_is_not_confirmed_after_the_store(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import gate_stored_first
    from scripts.swarm import fresh_proof

    heads, confirm = scheduler.BusInbox.heads, scheduler.BusInbox.confirm

    def confirming(inbox: scheduler.BusInbox) -> list[scheduler.Head]:
        found = heads(inbox)
        confirm(inbox)
        return found

    if fault:
        monkeypatch.setattr(scheduler.BusInbox, "confirm", lambda inbox: None)
    if fault == "confirmed at the read":
        monkeypatch.setattr(scheduler.BusInbox, "heads", confirming)
    assert gate_stored_first.kept() is not bool(fault)
    assert fresh_proof.CHECKS["lab-gate-stored-first"] is gate_stored_first.kept


@pytest.mark.feature("lab-gate-head-grade")
@pytest.mark.parametrize(
    "fault", ["", "removed first", "unread base dropped", "older push taken", "confirmed at the read"]
)
def test_the_registered_check_fails_once_the_lab_does_not_keep_an_event_until_its_grade_is_stored(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_event_kept
    from scripts.swarm import fresh_proof

    heads, start = scheduler.BusInbox.heads, scheduler.Scheduler._start

    def confirming(inbox: scheduler.BusInbox) -> list[scheduler.Head]:
        found = heads(inbox)
        inbox.confirm()
        return found

    def removing(lab: scheduler.Scheduler, *asked: Any) -> str:
        lab.client.hdel(scheduler.WAITING, "probe")
        return start(lab, *asked)

    if fault == "removed first":
        monkeypatch.setattr(scheduler.Scheduler, "_start", removing)
    if fault == "unread base dropped":
        monkeypatch.setattr(head_bases, "resolved", lambda request, bases, actions: None)
    if fault == "older push taken":
        monkeypatch.setattr(head_order, "late", lambda client, event, lane: False)
    if fault == "confirmed at the read":
        monkeypatch.setattr(scheduler.BusInbox, "heads", confirming)
    assert lab_event_kept.kept() is not bool(fault)
    assert fresh_proof.CHECKS["lab-event-kept"] is lab_event_kept.kept
