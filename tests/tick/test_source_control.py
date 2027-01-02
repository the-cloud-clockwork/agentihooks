import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.tick.adapters import fakes, github
from scripts.tick.deadline import Deadline
from scripts.tick.ports import Unsupported
from scripts.tick.ports import source_control as port

REFERENCE = port.ChangeRef("owner/project", 7)
PULL = {
    "number": 7,
    "state": "open",
    "head": {"sha": "head", "ref": "engineer-1", "repo": {"full_name": "fork-owner/project"}},
    "base": {"ref": "dev"},
    "merged": False,
    "html_url": "https://github.com/owner/project/pull/7",
    "body": "Closes #12",
    "draft": True,
}
OPTIONS = {"capture_output": True, "text": True, "check": True}
REST = {**OPTIONS, "run": subprocess.run}


class Recorder:
    def __init__(self, answers: list[object]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, list[str], dict[str, object]]] = []

    def __call__(self, caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        self.calls.append((caller, args, options))
        answer = self.answers.pop(0)
        output = answer if isinstance(answer, str) and answer.startswith("HTTP/") else json.dumps(answer)
        return subprocess.CompletedProcess(["gh", *args], 0, output, "")


def _provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list[object]
) -> tuple[github.GitHubSourceControl, Recorder]:
    recorder = Recorder(answers)
    monkeypatch.setattr(github.github_reads, "rest", recorder)
    return github.GitHubSourceControl("owner/project", tmp_path, "dev"), recorder


def _deadline() -> Deadline:
    return Deadline.after(9, clock=lambda: 0.0)


@pytest.mark.parametrize("operation", ["enqueue", "queue_health"])
def test_fake_without_queue_reports_unsupported(operation: str) -> None:
    provider = fakes.FakeSourceControl()
    deadline = Deadline.after(10, clock=lambda: 0.0)
    method = getattr(provider, operation)
    args = (REFERENCE,) if operation == "enqueue" else ()

    assert method(*args, deadline=deadline) == Unsupported(operation)
    assert provider.calls[-1].operation == operation
    assert provider.calls[-1].args == args
    assert provider.calls[-1].deadline is deadline
    assert provider.capabilities(deadline=deadline) == port.Capabilities(merge_queue=False)


def test_fake_with_queue_returns_supplied_answers() -> None:
    entry = port.QueueEntry(REFERENCE, 2)
    health = port.QueueHealth(1, ("QUEUED",))
    provider = fakes.FakeSourceControl({"enqueue": entry, "queue_health": health}, merge_queue=True)
    deadline = Deadline.after(10, clock=lambda: 0.0)

    assert provider.enqueue(REFERENCE, deadline=deadline) is entry
    assert provider.queue_health(deadline=deadline) is health
    assert provider.capabilities(deadline=deadline) == port.Capabilities(merge_queue=True)
    queued = fakes.FakeSourceControl(merge_queue=True)
    assert queued.enqueue(REFERENCE, deadline=deadline) == port.QueueEntry(REFERENCE, 1)
    assert queued.queue_health(deadline=deadline) == port.QueueHealth(0, ())


def test_fake_without_queue_returns_supplied_answers() -> None:
    entry = port.QueueEntry(REFERENCE, 4)
    provider = fakes.FakeSourceControl({"enqueue": entry})
    deadline = Deadline.after(10, clock=lambda: 0.0)

    assert provider.enqueue(REFERENCE, deadline=deadline) is entry
    assert provider.queue_health(deadline=deadline) == Unsupported("queue_health")


@pytest.mark.parametrize(
    "operation,args,answer",
    [
        ("change", (REFERENCE,), port.ChangeState(REFERENCE, "open", "head", "dev", False, "https://x/7")),
        ("merge", (REFERENCE,), port.Merged(REFERENCE, "sha")),
        ("comment", (REFERENCE, "body"), port.Comment(REFERENCE, "https://x/c")),
    ],
)
def test_fake_change_merge_and_comment_record_and_answer(
    operation: str, args: tuple[object, ...], answer: object
) -> None:
    provider = fakes.FakeSourceControl({operation: answer})
    deadline = Deadline.after(10, clock=lambda: 0.0)

    assert getattr(provider, operation)(*args, deadline=deadline) is answer
    assert provider.calls == [fakes.Call(operation, args, deadline)]
    with pytest.raises(TimeoutError):
        getattr(provider, operation)(*args, deadline=Deadline(0, clock=lambda: 0.0))
    assert len(provider.calls) == 1


def test_fake_reads_default_to_empty() -> None:
    provider = fakes.FakeSourceControl()
    deadline = Deadline.after(10, clock=lambda: 0.0)

    assert provider.checks(REFERENCE, deadline=deadline) == ()
    assert provider.runs(REFERENCE, deadline=deadline) == ()
    assert provider.tags(deadline=deadline) == ()
    assert [call.operation for call in provider.calls] == ["checks", "runs", "tags"]


def test_fake_refuses_expired_deadline() -> None:
    provider = fakes.FakeSourceControl()

    with pytest.raises(TimeoutError):
        provider.enqueue(REFERENCE, deadline=Deadline(0, clock=lambda: 0.0))
    assert provider.calls == []


def test_domain_types_preserve_provider_neutral_state() -> None:
    change = port.ChangeState(REFERENCE, "open", "head", "dev", False, "https://example.test/7")
    check = port.CheckState("lint", "completed", "success", "https://example.test/check/1")
    run = port.Run(19, "Tests", "head", "completed", "success", "https://example.test/run/19")

    assert change.reference == REFERENCE
    assert (change.state, change.head, change.base, change.merged, change.url) == (
        "open",
        "head",
        "dev",
        False,
        "https://example.test/7",
    )
    assert (check.name, check.status, check.conclusion, check.url) == (
        "lint",
        "completed",
        "success",
        "https://example.test/check/1",
    )
    assert (run.id, run.name, run.head, run.status, run.conclusion, run.url) == (
        19,
        "Tests",
        "head",
        "completed",
        "success",
        "https://example.test/run/19",
    )


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_change_uses_audited_reads_and_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [PULL])

    assert provider.change(REFERENCE, deadline=_deadline()) == port.ChangeState(
        REFERENCE,
        "open",
        "head",
        "dev",
        False,
        "https://github.com/owner/project/pull/7",
        "engineer-1",
        "Closes #12",
        True,
        "fork-owner/project",
    )
    assert recorder.calls == [
        ("tick.source_control", ["api", "repos/owner/project/pulls/7"], {"cwd": tmp_path, "timeout": 9, **REST})
    ]


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_change_names_its_head_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pull = {**PULL, "head": {"sha": "head", "ref": "engineer-2", "repo": None}}
    provider, _ = _provider(monkeypatch, tmp_path, [pull])

    change = provider.change(REFERENCE, deadline=_deadline())
    assert (change.head_branch, change.head_repository) == ("engineer-2", "")


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_change_reads_an_empty_body_as_no_text(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, _ = _provider(monkeypatch, tmp_path, [{**PULL, "body": None, "draft": False}])

    change = provider.change(REFERENCE, deadline=_deadline())
    assert (change.body, change.draft) == ("", False)


@pytest.mark.feature("panic-merged-fix-dev-run")
def test_github_change_reads_its_merge_commit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, _ = _provider(
        monkeypatch,
        tmp_path,
        [{**PULL, "merged": True, "merge_commit_sha": "m"}, {**PULL, "merge_commit_sha": None}, PULL],
    )

    merged, unset, absent = (provider.change(REFERENCE, deadline=_deadline()) for _ in range(3))
    assert (merged.merge_commit, unset.merge_commit, absent.merge_commit) == ("m", "", "")


@pytest.mark.feature("swarm-tick-source-control-port")
def test_a_change_record_defaults_to_no_body_and_not_a_draft() -> None:
    change = port.ChangeState(REFERENCE, "open", "head", "dev", False, "https://x/7")
    assert (change.head_branch, change.body, change.draft, change.head_repository) == ("", "", False, "")


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_command_is_the_one_gh_command_line() -> None:
    assert github.command(["pr", "view", "7"]) == ["gh", "pr", "view", "7"]
    assert github.command([]) == ["gh"]


def test_github_checks_read_the_current_head(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runs = {
        "check_runs": [
            {"name": "lint", "status": "completed", "conclusion": "success", "html_url": "https://c/1"},
            {"name": "tests", "status": "in_progress", "conclusion": None, "html_url": "https://c/2"},
        ]
    }
    statuses = {
        "statuses": [
            {"context": "Gate — Required", "state": "pending", "target_url": "https://s/1"},
            {"context": "sonar", "state": "success", "target_url": None},
            {"context": "deploy", "state": "error", "target_url": "https://s/3"},
        ]
    }
    provider, recorder = _provider(monkeypatch, tmp_path, [PULL, runs, statuses])

    assert provider.checks(REFERENCE, deadline=_deadline()) == (
        port.CheckState("lint", "completed", "success", "https://c/1"),
        port.CheckState("tests", "in_progress", None, "https://c/2"),
        port.CheckState("Gate — Required", "pending", None, "https://s/1"),
        port.CheckState("sonar", "completed", "success", ""),
        port.CheckState("deploy", "completed", "error", "https://s/3"),
    )
    assert recorder.calls[1][1] == ["api", "repos/owner/project/commits/head/check-runs?per_page=100&page=1"]
    assert recorder.calls[2][1] == ["api", "repos/owner/project/commits/head/status"]
    assert len(recorder.calls) == 3


def test_github_runs_read_the_current_head(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    row = {
        "id": 19,
        "name": "Tests",
        "head_sha": "head",
        "status": "completed",
        "conclusion": "failure",
        "html_url": "https://r/19",
    }
    provider, recorder = _provider(monkeypatch, tmp_path, [PULL, {"workflow_runs": [row]}])

    assert provider.runs(REFERENCE, deadline=_deadline()) == (
        port.Run(19, "Tests", "head", "completed", "failure", "https://r/19"),
    )
    assert recorder.calls[1][1] == ["api", "repos/owner/project/actions/runs?head_sha=head&per_page=100&page=1"]


def test_github_checks_follow_full_pages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    row = {"name": "lint", "status": "completed", "conclusion": "success", "html_url": "https://c/1"}
    provider, recorder = _provider(
        monkeypatch, tmp_path, [PULL, {"check_runs": [row] * 100}, {"check_runs": [row]}, {"statuses": []}]
    )

    assert len(provider.checks(REFERENCE, deadline=_deadline())) == 101
    assert [call[1][1] for call in recorder.calls[1:]] == [
        "repos/owner/project/commits/head/check-runs?per_page=100&page=1",
        "repos/owner/project/commits/head/check-runs?per_page=100&page=2",
        "repos/owner/project/commits/head/status",
    ]


def test_github_runs_stop_at_the_page_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    row = {"id": 1, "name": "T", "head_sha": "head", "status": "s", "conclusion": None, "html_url": "u"}
    pages: list[object] = [{"workflow_runs": [row] * 100} for _ in range(10)]
    provider, recorder = _provider(monkeypatch, tmp_path, [PULL, *pages])

    assert len(provider.runs(REFERENCE, deadline=_deadline())) == 1000
    assert len(recorder.calls) == 11
    assert recorder.calls[-1][1][1].endswith("&page=10")


def test_github_enqueue_pins_the_head(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pull = {"data": {"repository": {"mergeQueue": {"id": "Q"}, "pullRequest": {"id": "P", "headRefOid": "head"}}}}
    queued = {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"position": 3}}}}
    entries = {"data": {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": []}}}}}}
    provider, recorder = _provider(monkeypatch, tmp_path, [pull, entries, queued])

    assert provider.enqueue(REFERENCE, deadline=_deadline()) == port.QueueEntry(REFERENCE, 3)
    read, write = recorder.calls[0][1], recorder.calls[2][1]
    assert read[:4] == ["api", "graphql", "-f", f"query={github._PULL}"]
    assert read[4:] == ["-f", "owner=owner", "-f", "name=project", "-F", "number=7", "-f", "base=dev"]
    assert write[4:] == ["-f", "id=P", "-f", "head=head"]
    assert write[3] == f"query={github._ENQUEUE}"


def test_github_enqueue_without_queue_is_unsupported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pull = {"data": {"repository": {"mergeQueue": None, "pullRequest": {"id": "P", "headRefOid": "head"}}}}
    provider, recorder = _provider(monkeypatch, tmp_path, [pull])

    assert provider.enqueue(REFERENCE, deadline=_deadline()) == Unsupported("enqueue")
    assert len(recorder.calls) == 1


def test_github_merge_squashes_the_read_head(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [PULL, {"sha": "merged", "merged": True}])

    assert provider.merge(REFERENCE, deadline=_deadline()) == port.Merged(REFERENCE, "merged")
    assert recorder.calls[1][1] == [
        "api",
        "repos/owner/project/pulls/7/merge",
        "-X",
        "PUT",
        "-f",
        "sha=head",
        "-f",
        "merge_method=squash",
    ]


def test_github_queue_health_and_capabilities(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    entries = {"totalCount": 2, "nodes": [{"state": "QUEUED"}, {"state": "MERGEABLE"}]}
    queue = {"data": {"repository": {"mergeQueue": {"entries": entries}}}}
    provider, recorder = _provider(monkeypatch, tmp_path, [queue, queue])

    assert provider.queue_health(deadline=_deadline()) == port.QueueHealth(2, ("QUEUED", "MERGEABLE"))
    assert provider.capabilities(deadline=_deadline()) == port.Capabilities(merge_queue=True)
    assert recorder.calls[0][1][3] == f"query={github._QUEUE}"
    assert recorder.calls[0][1][4:] == ["-f", "owner=owner", "-f", "name=project", "-f", "base=dev"]


def test_github_without_queue(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    empty = {"data": {"repository": {"mergeQueue": None}}}
    provider, _ = _provider(monkeypatch, tmp_path, [empty, empty])

    assert provider.queue_health(deadline=_deadline()) == Unsupported("queue_health")
    assert provider.capabilities(deadline=_deadline()) == port.Capabilities(merge_queue=False)


def test_github_comment_posts_on_the_change(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [{"html_url": "https://c/9"}])

    assert provider.comment(REFERENCE, "hello", deadline=_deadline()) == port.Comment(REFERENCE, "https://c/9")
    assert recorder.calls[0][1] == ["api", "repos/owner/project/issues/7/comments", "-f", "body=hello"]


def test_github_issue_state_reads_the_issue(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [{"state": "open"}])

    assert provider.issue_state(REFERENCE, deadline=_deadline()) == "open"
    assert recorder.calls == [
        (github.CALLER, ["api", "repos/owner/project/issues/7"], {"cwd": tmp_path, "timeout": 9, **REST})
    ]


def test_github_close_issue_patches_its_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [{"state": "closed"}])

    assert provider.close_issue(REFERENCE, deadline=_deadline()) == "closed"
    assert recorder.calls[0][1] == ["api", "repos/owner/project/issues/7", "-X", "PATCH", "-f", "state=closed"]


def test_github_rate_limit_reads_the_core_quota(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    headers = (
        "HTTP/2.0 200 OK\r\nx-ratelimit-used: 40\r\nx-ratelimit-remaining: 4960\r\nx-ratelimit-reset: 1700\r\n\r\n{}"
    )
    provider, recorder = _provider(monkeypatch, tmp_path, [headers])
    assert provider.rate_limit(deadline=_deadline()) == port.RateLimit(40, 4960, 1700)
    assert recorder.calls[0][1] == ["api", "installation/repositories?per_page=1", "--include"]


def test_github_calls_run_through_subprocess_run_as_it_stands_at_call_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    seen: list[list[str]] = []

    def run(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        output = "HTTP/2.0 200 OK\r\nx-ratelimit-used: 1\r\nx-ratelimit-remaining: 2\r\nx-ratelimit-reset: 3\r\n\r\n{}"
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(subprocess, "run", run)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")
    assert provider.rate_limit(deadline=_deadline()) == port.RateLimit(1, 2, 3)
    assert seen == [["gh", "api", "installation/repositories?per_page=1", "--include"]]


@pytest.mark.feature("swarm-tick-source-control-port")
@pytest.mark.parametrize(
    "rows,expected",
    [
        (
            [{"merged_at": None}, {"merged_at": "2026-10-19T21:20:03Z"}, {"merged_at": "2026-10-20T00:00:00Z"}],
            "2026-10-19T21:20:03Z",
        ),
        ([{"merged_at": None}], None),
        ([], None),
    ],
)
def test_github_merged_at_reads_the_first_merged_change_carrying_a_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict[str, str | None]], expected: str | None
) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [rows])

    assert provider.merged_at("abc123", deadline=_deadline()) == expected
    assert recorder.calls == [
        (github.CALLER, ["api", "repos/owner/project/commits/abc123/pulls"], {"cwd": tmp_path, "timeout": 9, **REST})
    ]


def _open_page(urls: list[str], contexts: list[dict[str, str | None]], cursor: str | None) -> dict[str, object]:
    nodes = [
        {"url": url, "commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": contexts}}}}]}}
        for url in urls
    ]
    info = {"hasNextPage": cursor is not None, "endCursor": cursor}
    return {"data": {"repository": {"pullRequests": {"pageInfo": info, "nodes": nodes}}}}


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_open_changes_reads_each_open_pull_request_check_rollup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    contexts: list[dict[str, str | None]] = [
        {"__typename": "CheckRun", "name": "Tests", "conclusion": "FAILURE", "startedAt": "s", "completedAt": "c"},
        {"__typename": "CheckRun", "name": "Lint", "conclusion": None, "startedAt": "s", "completedAt": None},
        {"__typename": "StatusContext", "context": "Gate", "state": "PENDING", "createdAt": "g"},
    ]
    first = _open_page(["https://github.com/owner/project/pull/1"], contexts, "next")
    bare = {
        "url": "https://github.com/owner/project/pull/2",
        "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]},
    }
    second = {
        "data": {
            "repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [bare]}}
        }
    }
    provider, recorder = _provider(monkeypatch, tmp_path, [first, second])

    assert provider.open_changes(deadline=_deadline()) == (
        port.OpenChange(
            "https://github.com/owner/project/pull/1",
            (
                port.RollupCheck("Tests", "FAILURE", "c"),
                port.RollupCheck("Lint", None, "s"),
                port.RollupCheck("Gate", "PENDING", "g"),
            ),
        ),
        port.OpenChange("https://github.com/owner/project/pull/2", ()),
    )
    query = ["api", "graphql", "-f", f"query={github._OPEN}", "-f", "owner=owner", "-f", "name=project"]
    assert recorder.calls == [
        (github.CALLER, query, {"cwd": tmp_path, "timeout": 9, **REST}),
        (github.CALLER, [*query, "-f", "after=next"], {"cwd": tmp_path, "timeout": 9, **REST}),
    ]


def test_github_open_changes_reads_one_page_when_no_next_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [_open_page(["u0"], [], None)])

    assert provider.open_changes(deadline=_deadline()) == (port.OpenChange("u0", ()),)
    assert len(recorder.calls) == 1


def test_github_open_changes_stops_after_two_hundred_pull_requests_in_pages_of_twenty_five(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pages: list[object] = [_open_page([f"u{n}"], [], f"c{n}") for n in range(9)]
    provider, recorder = _provider(monkeypatch, tmp_path, pages)

    assert provider.open_changes(deadline=_deadline()) == tuple(port.OpenChange(f"u{n}", ()) for n in range(8))
    assert len(recorder.calls) == 8
    assert "pullRequests(states: OPEN, first: 25, after: $after)" in github._OPEN


def _refused(errors: object) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Return a rest stand in that raises a CalledProcessError carrying a partial open listing body and the errors."""
    tests = {"__typename": "CheckRun", "name": "Tests", "conclusion": "FAILURE", "startedAt": "s", "completedAt": "c"}
    rollup = {"contexts": {"nodes": [tests]}}
    shown = {"url": "u0", "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]}}
    hidden = {"url": "u1", "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}
    info = {"hasNextPage": False, "endCursor": None}
    data = {"repository": {"pullRequests": {"pageInfo": info, "nodes": [shown, hidden]}}}
    body = json.dumps({"data": data, "errors": errors})

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, ["gh", *args], body, "gh: Resource not accessible by integration")

    return rest


ROLLUP_PATH = ["repository", "pullRequests", "nodes", 1, "commits", "nodes", 0, "commit", "statusCheckRollup"]


def test_github_open_changes_reads_a_pull_request_whose_rollup_the_app_cannot_read_as_unchecked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    forbidden = [{"type": "FORBIDDEN", "path": ROLLUP_PATH, "message": "Resource not accessible by integration"}]
    monkeypatch.setattr(github.github_reads, "rest", _refused(forbidden))
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    shown = port.OpenChange("u0", (port.RollupCheck("Tests", "FAILURE", "c"),))
    assert provider.open_changes(deadline=_deadline()) == (shown, port.OpenChange("u1", ()))


def test_github_open_changes_pages_on_after_a_page_with_hidden_rollups(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hidden = {"url": "u0", "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}
    info = {"hasNextPage": True, "endCursor": "next"}
    first = {
        "data": {"repository": {"pullRequests": {"pageInfo": info, "nodes": [hidden]}}},
        "errors": [{"type": "FORBIDDEN", "path": ROLLUP_PATH}],
    }
    calls: list[list[str]] = []

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(1, ["gh", *args], json.dumps(first), "gh: Resource not accessible")
        return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(_open_page(["u1"], [], None)), "")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    assert provider.open_changes(deadline=_deadline()) == (port.OpenChange("u0", ()), port.OpenChange("u1", ()))
    assert calls[1][-2:] == ["-f", "after=next"]


@pytest.mark.parametrize(
    "errors",
    [
        [{"type": "NOT_FOUND", "path": ROLLUP_PATH, "message": "gone"}],
        [{"type": "FORBIDDEN", "path": ["repository", "pullRequests"], "message": "no"}],
        [{"type": "FORBIDDEN", "message": "no path"}],
        [{"type": "FORBIDDEN", "path": ["viewer", "statusCheckRollup"], "message": "elsewhere"}],
        [
            {"type": "FORBIDDEN", "path": ROLLUP_PATH, "message": "hidden"},
            {"type": "NOT_FOUND", "path": ROLLUP_PATH, "message": "gone"},
        ],
        {"type": "FORBIDDEN", "path": ROLLUP_PATH},
        ["FORBIDDEN"],
        [],
    ],
)
def test_github_open_changes_raises_any_other_listing_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, errors: object
) -> None:
    monkeypatch.setattr(github.github_reads, "rest", _refused(errors))
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    with pytest.raises(subprocess.CalledProcessError):
        provider.open_changes(deadline=_deadline())


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        None,
        "not json",
        json.dumps(["FORBIDDEN"]),
        json.dumps({"data": {"repository": None}, "errors": [{"type": "FORBIDDEN", "path": ROLLUP_PATH}]}),
        json.dumps({"data": None, "errors": [{"type": "FORBIDDEN", "path": ROLLUP_PATH}]}),
    ],
)
def test_github_open_changes_raises_a_refusal_with_no_listing_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stdout: str | None
) -> None:
    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, ["gh", *args], stdout, "gh: HTTP 502")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    with pytest.raises(subprocess.CalledProcessError):
        provider.open_changes(deadline=_deadline())


@pytest.mark.parametrize("enabled", [True, False])
def test_github_issues_enabled_reads_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool
) -> None:
    provider, recorder = _provider(monkeypatch, tmp_path, [{"has_issues": enabled, "has_wiki": not enabled}])

    assert provider.issues_enabled(deadline=_deadline()) is enabled
    assert recorder.calls == [(github.CALLER, ["api", "repos/owner/project"], {"cwd": tmp_path, "timeout": 9, **REST})]


def test_github_latest_runs_read_the_newest_runs_of_the_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [
        {
            "id": 5,
            "head_branch": "feature",
            "event": "pull_request",
            "status": "queued",
            "name": "Tests",
            "head_sha": "a",
        },
        {"id": 6, "head_branch": "dev", "event": "push", "status": "completed", "name": "Lint", "head_sha": None},
        {"id": 7, "head_branch": None, "event": "schedule", "status": "in_progress", "name": "Nightly"},
    ]
    provider, recorder = _provider(monkeypatch, tmp_path, [{"total_count": 3, "workflow_runs": rows}])

    assert provider.latest_runs(deadline=_deadline()) == (
        port.RepositoryRun(5, "feature", "pull_request", "queued", "a"),
        port.RepositoryRun(6, "dev", "push", "completed"),
        port.RepositoryRun(7, None, "schedule", "in_progress"),
    )
    assert recorder.calls == [
        (
            github.CALLER,
            ["api", "repos/owner/project/actions/runs?per_page=100"],
            {"cwd": tmp_path, "timeout": 9, **REST},
        )
    ]


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_workflow_runs_read_every_page_of_one_workflow_since_a_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    row = {
        "id": 8,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "success",
        "head_branch": "feature",
        "head_sha": "abc",
        "created_at": "2026-10-08T10:00:00Z",
        "run_started_at": "2026-10-08T10:01:00Z",
        "updated_at": "2026-10-08T10:06:00Z",
        "run_attempt": 2,
        "name": "Tests",
    }
    first = [{**row, "id": index} for index in range(100)]
    provider, recorder = _provider(monkeypatch, tmp_path, [{"workflow_runs": first}, {"workflow_runs": [row]}])

    found = provider.workflow_runs("test.yml", "pull_request", "success", "2026-10-07T10:06:40Z", deadline=_deadline())

    assert len(found) == 101
    assert found[-1] == port.WorkflowRun(
        8,
        "pull_request",
        "completed",
        "success",
        "feature",
        "abc",
        "2026-10-08T10:00:00Z",
        "2026-10-08T10:01:00Z",
        "2026-10-08T10:06:00Z",
        2,
    )
    path = (
        "repos/owner/project/actions/workflows/test.yml/runs?event=pull_request&status=success"
        "&exclude_pull_requests=true&created=>=2026-10-07T10:06:40Z&per_page=100"
    )
    assert recorder.calls == [
        (github.CALLER, ["api", f"{path}&page=1"], {"cwd": tmp_path, "timeout": 9, **REST}),
        (github.CALLER, ["api", f"{path}&page=2"], {"cwd": tmp_path, "timeout": 9, **REST}),
    ]


@pytest.mark.feature("swarm-tick-source-control-port")
@pytest.mark.parametrize("code,stderr", [(0, b""), (1, b"HTTP 502")])
def test_github_download_reads_raw_bytes_under_the_named_reader(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, stderr: bytes
) -> None:
    seen: list[tuple[str, list[str], dict[str, object]]] = []

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append((caller, args, options))
        return subprocess.CompletedProcess(["gh", *args], code, b"PK\x03", stderr)

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")
    path = "repos/owner/project/actions/artifacts/3/zip"

    with github.github_reads.calling("waits.checks"):
        if code:
            with pytest.raises(subprocess.CalledProcessError) as raised:
                provider.download(path, deadline=_deadline())
            assert (raised.value.returncode, raised.value.stderr) == (1, b"HTTP 502")
        else:
            assert provider.download(path, deadline=_deadline()) == b"PK\x03"
    assert seen == [
        (
            "waits.checks",
            ["api", path],
            {"run": subprocess.run, "cwd": tmp_path, "timeout": 9, "capture_output": True, "quota_headers": True},
        )
    ]


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_download_outside_a_named_reader_counts_as_the_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    callers: list[str] = []

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        callers.append(caller)
        return subprocess.CompletedProcess(["gh", *args], 0, b"{}", b"")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    assert provider.download("rate_limit", deadline=_deadline()) == b"{}"
    assert callers == [github.CALLER]


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_graph_returns_the_whole_body_under_the_named_reader(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, list[str], dict[str, object]]] = []
    body = {"data": {"p0": None}, "errors": [{"path": ["p0"]}]}

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        seen.append((caller, args, options))
        return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(body), "")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    with github.github_reads.calling("swarm.checks"):
        assert provider.graph("{q}", {"url": "u", "id": "c"}, deadline=_deadline()) == body
    assert github.github_reads.counts(0, float("inf")) == {"swarm.checks": 1}
    charged = (github.github_reads.home() / "charged.jsonl").read_text().splitlines()
    assert [json.loads(row)["endpoint"] for row in charged] == ["graphql"]
    assert seen == [
        (
            "swarm.checks",
            ["api", "graphql", "-f", "query={q}", "-f", "url=u", "-f", "id=c"],
            {"cwd": tmp_path, "timeout": 9, **REST},
        )
    ]


@pytest.mark.feature("swarm-tick-source-control-port")
@pytest.mark.parametrize("held", [True, False])
def test_github_backoff_reads_and_holds_the_shared_swarm_backoff(
    held: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    holds: list[str] = []

    def hold(endpoint: str, deadline: Deadline | None = None) -> float:
        holds.append(endpoint)
        return 0.0

    monkeypatch.setattr(github.run_wait, "backing_off", lambda: held)
    monkeypatch.setattr(github.run_wait, "hold", hold)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    assert provider.backing_off(deadline=_deadline()) is held
    assert holds == []
    provider.hold("graphql", deadline=_deadline())
    assert holds == ["graphql"]


@pytest.mark.feature("swarm-tick-source-control-port")
@pytest.mark.parametrize(("step", "bound"), [(600.0, 20.0), (5.0, 5.0)])
def test_github_hold_reads_the_reset_within_the_step_deadline_and_twenty_seconds(
    step: float, bound: float, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, float]] = []

    def hold(endpoint: str, deadline: Deadline) -> float:
        seen.append((endpoint, deadline.remaining))
        return 0.0

    monkeypatch.setattr(github.run_wait, "hold", hold)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    provider.hold("graphql", deadline=Deadline.after(step, clock=lambda: 0.0))
    assert seen == [("graphql", bound)]


@pytest.mark.feature("swarm-tick-source-control-port")
def test_github_graph_outside_a_named_reader_counts_as_the_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    callers: list[str] = []

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        callers.append(caller)
        return subprocess.CompletedProcess(["gh", *args], 0, "{}", "")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    assert provider.graph("{q}", {}, deadline=_deadline()) == {}
    assert callers == [github.CALLER]


@pytest.mark.parametrize("body", ["", "{}"])
def test_github_cancel_run_posts_the_cancel_without_reading_a_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str
) -> None:
    seen: list[tuple[str, list[str], dict[str, object]]] = []

    def rest(caller: str, args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        seen.append((caller, args, options))
        return subprocess.CompletedProcess(["gh", *args], 0, body, "")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    assert provider.cancel_run(5, deadline=_deadline()) is None
    assert seen == [
        (
            github.CALLER,
            ["api", "repos/owner/project/actions/runs/5/cancel", "-X", "POST"],
            {"cwd": tmp_path, "timeout": 9, **REST},
        )
    ]


@pytest.mark.parametrize(
    "operation,args,answer",
    [
        ("issue_state", (REFERENCE,), "open"),
        ("close_issue", (REFERENCE,), "closed"),
        ("rate_limit", (), port.RateLimit(1, 2, 3)),
        ("issues_enabled", (), True),
        ("latest_runs", (), (port.RepositoryRun(1, "feature", "push", "queued"),)),
        ("cancel_run", (5,), None),
        ("merged_at", ("abc123",), "2026-10-19T21:20:03Z"),
        ("open_changes", (), (port.OpenChange("u", (port.RollupCheck("Tests", "FAILURE", "t"),)),)),
        ("workflow_runs", ("test.yml", "push", "success", "2026-10-07T10:06:40Z"), ()),
        ("download", ("repos/owner/project/actions/artifacts/3/zip",), b"PK"),
        ("graph", ("{q}", {"url": "u"}), {"data": {}}),
        ("backing_off", (), True),
        ("hold", ("graphql",), None),
    ],
)
def test_fake_issue_and_rate_limit_tools_record_and_answer(
    operation: str, args: tuple[object, ...], answer: object
) -> None:
    provider = fakes.FakeSourceControl({operation: answer})
    deadline = Deadline.after(10, clock=lambda: 0.0)

    assert getattr(provider, operation)(*args, deadline=deadline) is answer
    assert provider.calls == [fakes.Call(operation, args, deadline)]


def test_github_tags_read_the_matching_refs_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    refs = [{"ref": "refs/tags/v1.0.0", "object": {"sha": "a1"}}, {"ref": "refs/tags/v1.1.0", "object": {"sha": "c3"}}]
    provider, recorder = _provider(monkeypatch, tmp_path, [refs])

    assert provider.tags(deadline=_deadline()) == (port.Tag("v1.0.0", "a1"), port.Tag("v1.1.0", "c3"))
    assert recorder.calls == [
        (
            github.CALLER,
            ["api", "repos/owner/project/git/matching-refs/tags"],
            {"cwd": tmp_path, "timeout": 9, **REST},
        )
    ]


def test_github_defaults() -> None:
    provider = github.GitHubSourceControl("owner/project", Path("."), "main")

    assert provider.base == "main"
    assert provider.gh is None
    assert github.CALLER == "tick.source_control"


@pytest.mark.parametrize(
    "operation,args",
    [
        ("change", (REFERENCE,)),
        ("checks", (REFERENCE,)),
        ("runs", (REFERENCE,)),
        ("enqueue", (REFERENCE,)),
        ("merge", (REFERENCE,)),
        ("queue_health", ()),
        ("tags", ()),
        ("comment", (REFERENCE, "body")),
        ("capabilities", ()),
        ("issue_state", (REFERENCE,)),
        ("close_issue", (REFERENCE,)),
        ("rate_limit", ()),
        ("issues_enabled", ()),
        ("latest_runs", ()),
        ("cancel_run", (5,)),
        ("merged_at", ("abc123",)),
        ("open_changes", ()),
    ],
)
def test_github_expired_deadline_prevents_external_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, operation: str, args: tuple[object, ...]
) -> None:
    def refuse(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        pytest.fail("expired deadline reached the provider")

    monkeypatch.setattr(github.github_reads, "rest", refuse)
    provider = github.GitHubSourceControl("owner/project", tmp_path, "dev")

    with pytest.raises(TimeoutError, match="^tool deadline expired$"):
        getattr(provider, operation)(*args, deadline=Deadline(0, clock=lambda: 0.0))


def test_the_feature_map_names_the_source_control_port_seam() -> None:
    root = Path(__file__).resolve().parents[2]
    entries = {entry["id"]: entry for entry in json.loads((root / "feature-map.json").read_text())["features"]}
    entry = entries["swarm-tick-source-control-port"]
    assert entry["seam"] == "The source control port in scripts.tick.ports.source_control and its GitHub adapter"
    assert all(test.startswith("tests/tick/test_source_control.py::") for test in entry["tests"])
