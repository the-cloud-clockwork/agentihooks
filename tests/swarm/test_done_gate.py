from typing import Any

import pytest

from scripts.swarm import done_gate, ledger_events
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import RedisStore, SwarmError

URL = "https://github.com/o/r/pull/9"
DAY_MS = 24 * 60 * 60_000
NOW = 10 * DAY_MS


def pull(state):
    return PullRequest(state, 1 if state == "MERGED" else None, 1, False)


def github(state):
    seen = []

    def read(url):
        seen.append(url)
        return None if state is None else pull(state)

    read.seen = seen
    return read


@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_code_or_ci_task_closes_only_on_a_merged_pull_request(kind):
    task, read = {"id": "t1", "kind": kind}, github("MERGED")
    assert done_gate.refusal(task, URL, read) == ""
    assert read.seen == [URL]
    assert done_gate.refusal(task, URL, github("OPEN")) == (
        f"pull request {URL} is open, not merged; merge it, then run swarm done again"
    )
    assert done_gate.refusal(task, URL, github("CLOSED")) == (
        f"pull request {URL} is closed, not merged; merge it, then run swarm done again"
    )


LANDED = f"https://github.com/o/r/commit/{'a' * 40}"


@pytest.mark.feature("direct-landing-closes-its-task")
def test_a_direct_landing_is_proven_only_by_a_commit_dev_contains() -> None:
    task = {"id": "t1", "kind": "ci"}
    assert done_gate.off_dev(task, LANDED, lambda url: "Land t1") == ""
    assert done_gate.off_dev(task, LANDED, lambda url: "").startswith(
        f"commit {LANDED} is not on dev or cannot be read"
    )
    assert done_gate.off_dev(task, LANDED, lambda url: None) == (
        f"could not read commit {LANDED} from GitHub; run swarm done again when it answers"
    )


@pytest.mark.feature("direct-landing-closes-its-task")
@pytest.mark.parametrize(
    ("message", "proves"),
    [
        ("Fix it\n\nRefs #42", True),
        ("t-fast: fix", True),
        ("Refs #421", False),
        ("t-fast-two: fix", False),
        ("x", False),
    ],
)
def test_a_landed_commit_proves_only_the_task_its_message_names(message: str, proves: bool) -> None:
    task = {"id": "t-fast", "issue_url": "https://github.com/o/r/issues/42"}
    assert (done_gate.off_dev(task, LANDED, lambda url: message) == "") is proves


@pytest.mark.feature("direct-landing-closes-its-task")
@pytest.mark.parametrize(
    "task",
    [
        {"id": "t1", "split": ["one", "two"]},
        {"id": "t1", "kind": "ops", "split": ["one", "two"]},
        {"id": "t1", "kind": "tune", "split": ["one", "two"]},
        {"id": "t1", "kind": "research"},
    ],
)
def test_a_split_task_and_a_task_of_another_kind_never_close_on_a_commit(task: dict[str, object]) -> None:
    assert done_gate.off_dev(task, LANDED, lambda url: pytest.fail("read GitHub")).startswith("--commit closes only ")


@pytest.mark.feature("direct-landing-closes-its-task")
@pytest.mark.parametrize(
    ("status", "found"), [("ahead", "Land t1"), ("identical", "Land t1"), ("diverged", ""), ("behind", "")]
)
def test_dev_contains_a_commit_it_is_ahead_of_or_identical_to(
    monkeypatch: pytest.MonkeyPatch, status: str, found: str
) -> None:
    answers = {
        f"repos/o/r/compare/{'a' * 40}...dev?per_page=1": {"status": status},
        f"repos/o/r/commits/{'a' * 40}": {"commit": {"message": "Land t1"}},
    }
    monkeypatch.setattr(ledger_events.merge_queue, "rest", lambda path, run: answers[path])
    assert ledger_events.landed(LANDED) == found


@pytest.mark.feature("direct-landing-closes-its-task")
@pytest.mark.parametrize(("error", "found"), [("gh: Not Found (HTTP 404)", ""), ("gh: timed out", None)])
def test_an_unknown_commit_is_not_on_dev_and_a_silent_github_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, error: str, found: str | None
) -> None:
    def rest(path: str, run: object) -> dict[str, str]:
        raise SwarmError(error)

    monkeypatch.setattr(ledger_events.merge_queue, "rest", rest)
    assert ledger_events.landed(LANDED) == found


@pytest.mark.feature("direct-landing-closes-its-task")
@pytest.mark.parametrize("link", ["a" * 40, LANDED[:-1], URL, LANDED.replace("github.com", "example.com")])
def test_only_a_full_github_commit_link_is_read(monkeypatch: pytest.MonkeyPatch, link: str) -> None:
    monkeypatch.setattr(ledger_events.merge_queue, "rest", None)
    assert ledger_events.landed(link) == ""


def test_distributed_outcomes_cannot_use_the_legacy_final_mutation_path(monkeypatch):
    from scripts.swarm.store import SwarmError
    from tests.sv2_ctl02_cases import build

    state, authority, controller, clock, start = build(monkeypatch)
    assert done_gate.require_local(state, authority.slug, "task") is None
    _, token = start()
    authority.admit(token, 30_000)
    with pytest.raises(SwarmError, match="controller outcome"):
        done_gate.require_local(state, authority.slug, "task")


@pytest.mark.parametrize("record", ["task-authority", "claim-journal"])
def test_either_distributed_record_alone_blocks_legacy_completion(record):
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError
    from tests.swarm.test_merge_queue import swarm_of

    state = swarm_of("eng")
    section, value = ("claims", {}) if record == "task-authority" else ("journals", [])
    fencing.write(state, "sw", lambda doc: doc[section].update({"t1": value}))
    with pytest.raises(SwarmError, match="^distributed final mutations require the controller outcome path$"):
        done_gate.require_local(state, "sw", "t1")


def test_merge_target_requires_the_recorded_task_and_checks_shared_links():
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError
    from tests.swarm.test_merge_queue import swarm_of

    state = swarm_of("eng")
    rows = [{"id": "t1", "pr_url": URL}, {"id": "t2", "pr_url": URL}]
    assert done_gate.require_target(state, "sw", "t1", URL, rows) is None
    with pytest.raises(SwarmError, match="^final integration must target this task's recorded pull request$"):
        done_gate.require_target(state, "sw", "missing", URL, rows)
    fencing.write(state, "sw", lambda doc: doc["claims"].update({"t2": {}}))
    with pytest.raises(SwarmError, match="controller outcome"):
        done_gate.require_target(state, "sw", "t1", URL, rows)


@pytest.mark.feature("merge-queue-task-pulls")
def test_merge_target_accepts_every_declared_pull_and_refuses_other_pulls() -> None:
    from scripts.swarm import fencing
    from scripts.swarm.store import SwarmError
    from tests.swarm.test_merge_queue import swarm_of

    state = swarm_of("eng")
    first, staged, other = (f"https://github.com/o/r/pull/{n}" for n in (7, 8, 6))
    scopes = {first: {"kind": "prerequisite", "scope": "tests first"}, staged: {"kind": "stage", "scope": "one"}}
    rows = [{"id": "t1", "pr_url": URL, "pull_scopes": scopes}]
    for url in (first, staged, URL):
        assert done_gate.require_target(state, "sw", "t1", url, rows) is None
    with pytest.raises(SwarmError, match="^final integration must target this task's recorded pull request$"):
        done_gate.require_target(state, "sw", "t1", other, rows)
    rows.append({"id": "t2", "pr_url": other, "pull_scopes": {first: {"kind": "prerequisite", "scope": "shared"}}})
    fencing.write(state, "sw", lambda doc: doc["claims"].update({"t2": {}}))
    with pytest.raises(SwarmError, match="controller outcome"):
        done_gate.require_target(state, "sw", "t1", first, rows)


@pytest.mark.feature("merge-queue-task-pulls")
@pytest.mark.parametrize(
    "branch, admitted",
    [
        ("engineer-a1b2c3-0001", True),
        ("engineer-a1b2c3-0001-3", True),
        ("engineer-a1b2c3-0001-tmp-1", False),
        ("engineer-a1b2c3-00012", False),
        ("engineer-a1b2c3-0002", False),
    ],
)
def test_merge_target_admits_an_unnamed_pull_only_on_a_claimant_worktree_branch(
    monkeypatch: pytest.MonkeyPatch, branch: str, admitted: bool
) -> None:
    from scripts.swarm import pull_head
    from scripts.swarm.store import SwarmError
    from tests.swarm.test_merge_queue import swarm_of

    opened = "https://github.com/o/r/pull/12"
    reads: list[str] = []
    monkeypatch.setattr(
        pull_head, "pull_branch", lambda url: reads.append(url) or pull_head.PullHead(branch, "", 12, "")
    )
    rows = [{"id": "t1", "pr_url": URL}]
    if admitted:
        assert done_gate.require_target(swarm_of("eng"), "sw", "t1", opened, rows, "engineer@a1b2c3-0001") is None
    else:
        with pytest.raises(SwarmError, match="^final integration must target this task's recorded pull request$"):
            done_gate.require_target(swarm_of("eng"), "sw", "t1", opened, rows, "engineer@a1b2c3-0001")
    assert reads == [opened]


@pytest.mark.feature("merge-queue-task-pulls")
def test_merge_target_reads_no_branch_for_another_tasks_pull_or_without_a_claimant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import pull_head
    from scripts.swarm.store import SwarmError
    from tests.swarm.test_merge_queue import swarm_of

    theirs, unnamed = (f"https://github.com/o/r/pull/{n}" for n in (13, 14))
    monkeypatch.setattr(pull_head, "pull_branch", lambda url: pytest.fail(f"read the branch of {url}"))
    rows = [{"id": "t1", "pr_url": URL}, {"id": "t2", "pr_url": theirs}]
    for url, claimant in ((theirs, "engineer@a1b2c3-0001"), (unnamed, "")):
        with pytest.raises(SwarmError, match="^final integration must target this task's recorded pull request$"):
            done_gate.require_target(swarm_of("eng"), "sw", "t1", url, rows, claimant)


def test_a_task_without_a_kind_is_gated_as_code():
    assert done_gate.refusal({"id": "t1"}, "", github("MERGED")) == (
        "a code task is done only with its merged pull request or its commit on dev: give --pr <url>, or "
        "--commit <GitHub commit link> for a direct landing"
    )


def test_an_unreadable_pull_request_is_refused_with_a_retry():
    assert done_gate.refusal({"kind": "ci"}, URL, github(None)) == (
        f"could not read pull request {URL} from GitHub; run swarm done again when it answers"
    )


@pytest.mark.parametrize("kind", ["ops", "tune", "troubleshoot", "research", "plan"])
def test_other_kinds_without_a_pull_request_never_read_github(kind):
    read = github("OPEN")
    assert done_gate.refusal({"kind": kind}, "", read) == ""
    assert read.seen == []


class Ledger:
    def __init__(self):
        self.updates, self.comments = [], []

    def update_task(self, slug, task_id, fields, by="swarm"):
        assert (slug, by) == ("sw", "swarm")
        self.updates.append((task_id, fields))

    def comment(self, slug, task_id, text, by):
        assert slug == "sw"
        self.comments.append((task_id, text, by))


def done(task_id, by, at=NOW - 60_000):
    return {"kind": "task done", "target": f"tasks/{task_id}", "by": by, "at": at}


def doc(tasks, events):
    return {"tasks": tasks, "_meta": {"events": events}}


def task(task_id="t1", **fields):
    return {"id": task_id, "state": "done", "kind": "code", "pr_url": URL, **fields}


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


def recheck(store, document, state, slug="sw"):
    ledger, read = Ledger(), github(state)
    actions = done_gate.recheck_pass(store, slug, document, ledger, NOW, read)
    return actions, ledger, read


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_the_tick_reopens_a_task_an_agent_marked_done_before_its_pull_request_merged(store, state):
    document = doc([task()], [done("t1", "engineer@a1b2c3-0001")])
    actions, ledger, _ = recheck(store, document, state)
    word = state.lower()
    assert actions == [f"task t1 reopened, its pull request is {word}"]
    assert ledger.updates == [("t1", {"state": "open", "claimed_by": "", "pr_url": URL})]
    assert ledger.comments == [
        (
            "t1",
            f"Reopened by the swarm: its pull request {URL} is {word}, not merged. "
            "A code task that records a pull request stays done only once that pull request merges.",
            "swarm",
        )
    ]


def test_a_merged_pull_request_is_read_once(store):
    document = doc([task(), task("t2", kind="ci")], [done("t1", "engineer@a1b2c3-0001"), done("t2", "ci@a1b2c3-0001")])
    actions, ledger, read = recheck(store, document, "MERGED")
    assert (actions, ledger.updates, read.seen) == ([], [], [URL])
    seen = store.key("sw", "done-merged", URL)
    assert (store.redis.get(seen), store.redis.ttl(seen)) == ("1", done_gate.SEEN_TTL_S)
    actions, ledger, read = recheck(store, document, "OPEN")
    assert (actions, ledger.updates, read.seen) == ([], [], [])


def test_the_merged_mark_belongs_to_one_swarm_and_one_pull_request(store):
    other = "https://github.com/o/r/pull/10"
    store.redis.set(store.key("other", "done-merged", URL), 1)
    store.redis.set(store.key("sw", "done-merged", other), 1)
    actions, _, read = recheck(store, doc([task()], [done("t1", "engineer@a1b2c3-0001")]), "OPEN")
    assert (actions, read.seen) == (["task t1 reopened, its pull request is open"], [URL])


@pytest.mark.parametrize("skipped", ["merged", "unread", "manual"])
def test_one_skipped_task_never_stops_the_pass(store, skipped):
    first = task("t1", pr_url="https://github.com/o/r/pull/1")
    if skipped == "manual":
        first["state"] = "open"
    if skipped == "merged":
        store.redis.set(store.key("sw", "done-merged", first["pr_url"]), 1)
    events = [done("t1", "engineer@a1b2c3-0001"), done("t2", "engineer@a1b2c3-0002")]
    ledger, read = Ledger(), (lambda url: None if skipped == "unread" and url == first["pr_url"] else pull("OPEN"))
    actions = done_gate.recheck_pass(store, "sw", doc([first, task("t2")], events), ledger, NOW, read)
    assert actions == ["task t2 reopened, its pull request is open"]


def test_a_merged_task_never_stops_the_pass(store):
    first = task("t1", pr_url="https://github.com/o/r/pull/1")
    events = [done("t1", "engineer@a1b2c3-0001"), done("t2", "engineer@a1b2c3-0002")]
    ledger, read = Ledger(), (lambda url: pull("MERGED" if url == first["pr_url"] else "CLOSED"))
    actions = done_gate.recheck_pass(store, "sw", doc([first, task("t2")], events), ledger, NOW, read)
    assert actions == ["task t2 reopened, its pull request is closed"]


def test_a_ledger_without_tasks_reads_nothing(store):
    actions, _, read = recheck(store, {"_meta": {"events": [done("t1", "engineer@a1b2c3-0001")]}}, "OPEN")
    assert (actions, read.seen) == ([], [])


def test_an_unread_pull_request_leaves_the_task_done_and_is_read_again(store):
    document = doc([task()], [done("t1", "engineer@a1b2c3-0001")])
    actions, ledger, read = recheck(store, document, None)
    assert (actions, ledger.updates, read.seen) == ([], [], [URL])
    actions, _, _ = recheck(store, document, "OPEN")
    assert actions == ["task t1 reopened, its pull request is open"]


@pytest.mark.parametrize("by", ["master@a1b2c3-0001", "operator", "swarm", "planner@a1b2c3-0001"])
def test_a_done_marked_outside_the_worker_lanes_stands(store, by):
    actions, ledger, read = recheck(store, doc([task()], [done("t1", by)]), "OPEN")
    assert (actions, ledger.updates, read.seen) == ([], [], [])


def test_only_the_latest_done_counts(store):
    events = [done("t1", "engineer@a1b2c3-0001", NOW - 120_000), done("t1", "master@a1b2c3-0001")]
    actions, _, read = recheck(store, doc([task()], events), "OPEN")
    assert (actions, read.seen) == ([], [])
    events = [done("t1", "master@a1b2c3-0001", NOW - 120_000), done("t1", "engineer@a1b2c3-0001")]
    actions, _, _ = recheck(store, doc([task()], events), "OPEN")
    assert actions == ["task t1 reopened, its pull request is open"]


def test_a_done_older_than_a_day_is_not_read(store):
    old = done("t1", "engineer@a1b2c3-0001", NOW - DAY_MS - 1)
    actions, _, read = recheck(store, doc([task()], [old]), "OPEN")
    assert (actions, read.seen) == ([], [])
    edge = done("t1", "engineer@a1b2c3-0001", NOW - DAY_MS)
    actions, _, _ = recheck(store, doc([task()], [edge]), "OPEN")
    assert actions == ["task t1 reopened, its pull request is open"]


@pytest.mark.parametrize(
    "row",
    [
        task(state="open"),
        task(state="pr"),
        task(kind="ops"),
        task(kind="research"),
        task(pr_url=""),
        {"id": "t1", "state": "done", "kind": "code"},
    ],
)
def test_only_done_code_and_ci_tasks_with_a_pull_request_are_read(store, row):
    actions, _, read = recheck(store, doc([row], [done("t1", "engineer@a1b2c3-0001")]), "OPEN")
    assert (actions, read.seen) == ([], [])


def test_events_for_missing_tasks_or_other_targets_are_skipped(store):
    events = [
        done("gone", "engineer@a1b2c3-0001"),
        {"kind": "task done", "target": "phases/p1", "by": "engineer@a1b2c3-0001", "at": NOW},
        {"kind": "task pr", "target": "tasks/t1", "by": "engineer@a1b2c3-0001", "at": NOW},
    ]
    actions, _, read = recheck(store, doc([task()], events), "OPEN")
    assert (actions, read.seen) == ([], [])


def test_a_ledger_without_events_reads_nothing(store):
    actions, _, read = recheck(store, {"tasks": [task()]}, "OPEN")
    assert (actions, read.seen) == ([], [])


def landings(monkeypatch: pytest.MonkeyPatch, message: str | None) -> list[str]:
    """Answer every commit read with the message and return the links read."""
    seen: list[str] = []

    def read(link: str) -> str | None:
        seen.append(link)
        return message

    monkeypatch.setattr(ledger_events, "landed", read)
    return seen


@pytest.mark.feature("done-recheck-accepts-dev-commit")
@pytest.mark.parametrize("given", [{}, {"evidence": "the short set is green"}])
def test_a_task_closed_by_its_commit_on_dev_stays_done_beside_an_old_closed_pull_request(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, given: dict[str, str]
) -> None:
    seen = landings(monkeypatch, "Land t1")
    row = task(proof=done_gate.evidenced(task(), given, LANDED))
    document = doc([row], [done("t1", "engineer@a1b2c3-0001")])
    for _ in range(2):
        actions, ledger, _ = recheck(store, document, "CLOSED")
        assert (actions, ledger.updates, ledger.comments) == ([], [], [])
    assert seen == [LANDED]
    kept = store.key("sw", "done-landed", "t1", LANDED)
    assert (store.redis.get(kept), store.redis.ttl(kept)) == ("1", done_gate.SEEN_TTL_S)


@pytest.mark.feature("done-recheck-accepts-dev-commit")
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({}, "Land t1"),
        ({"proof": {"evidence": "the short set is green"}}, "Land t1"),
        ({"proof": {"evidence": LANDED}}, ""),
        ({"proof": {"evidence": LANDED}}, "Land t2"),
        ({"proof": {"evidence": LANDED}, "split": ["one", "two"]}, "Land t1"),
    ],
    ids=["no proof", "no commit", "commit off dev", "commit of another task", "split"],
)
def test_a_done_task_without_its_own_commit_on_dev_still_reopens_on_a_closed_pull_request(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], message: str
) -> None:
    landings(monkeypatch, message)
    actions, ledger, _ = recheck(store, doc([task(**fields)], [done("t1", "engineer@a1b2c3-0001")]), "CLOSED")
    assert actions == ["task t1 reopened, its pull request is closed"]
    assert ledger.updates == [("t1", {"state": "open", "claimed_by": "", "pr_url": URL})]


@pytest.mark.feature("done-recheck-accepts-dev-commit")
def test_a_silent_github_leaves_a_task_with_a_commit_proof_done_until_it_answers(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = doc([task(proof={"evidence": LANDED})], [done("t1", "engineer@a1b2c3-0001")])
    landings(monkeypatch, None)
    assert recheck(store, document, "CLOSED")[0] == []
    landings(monkeypatch, "")
    assert recheck(store, document, "CLOSED")[0] == ["task t1 reopened, its pull request is closed"]


@pytest.mark.feature("done-recheck-accepts-dev-commit")
def test_a_merged_pull_request_needs_no_read_of_the_commit(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = landings(monkeypatch, "Land t1")
    document = doc([task(proof={"evidence": LANDED})], [done("t1", "engineer@a1b2c3-0001")])
    assert recheck(store, document, "MERGED")[0] == []
    assert seen == []
