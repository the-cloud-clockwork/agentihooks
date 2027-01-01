import dataclasses
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import park_commit_link
from scripts.gates import Call, Who
from scripts.gates.base import Decision
from scripts.gates.claim_stop import ClaimStop
from scripts.gates.verdicts import Verdicts
from scripts.handoff import check as handoff_check
from scripts.handoff import transfers
from scripts.inbox.seats import SeatRegistry
from scripts.swarm import cli, dispatcher, done_gate, fresh_proof, ledger_events, publish_queue, stack
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_comments, ledger_kinds, task_dependencies
from scripts.tick.adapters.fakes import FakeSourceControl
from scripts.tick.deadline import Deadline
from scripts.tick.ports.source_control import ChangeRef, ChangeState, Comment
from scripts.tick.steps import agents as agent_steps
from tests.helpers import store_seed
from tests.swarm.memory_fixture import tmp_path
from tests.swarm.test_cli import HANDOFF, env
from tests.swarm.test_ready import seated

_fixture = env, tmp_path
AGENT = "engineer@a1b2c3-0001"
HEAD = "a" * 40
BASE = "b" * 40
ISSUE = "https://github.com/o/r/issues/7"
COMMENTS = "repos/o/r/issues/7/comments"
REPO_READ = ["gh", "api", "repos/o/r"]
NOW = 5_000
NOTE = "The next engineer restacks it onto dev and finishes it."
READ_FIRST = "- ledger:sw/tasks/t1 the task and its contract\n"
ROOT = "/home/me/dev/worktrees"
TOP = f"{ROOT}/repo/engineer-a1b2c3-0001"
LOCATE = [
    ["git", "rev-parse", "--show-toplevel"],
    ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
    ["bash", str(stack.WT_SCRIPT), "root"],
]
REMOVE = ["bash", str(stack.WT_SCRIPT), "done", "engineer-a1b2c3-0001", "--repo", TOP, "--pushed"]


class Shell:
    def __init__(self):
        self.calls, self.remote, self.issues, self.fail = [], HEAD, json.dumps({"has_issues": True}), ()
        self.status, self.top, self.origin, self.probe = "", TOP, "git@github.com:O/r.git", ""

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        code = int(
            tuple(argv[:3]) in self.fail or (argv[:3] == ["git", "merge-base", "--is-ancestor"] and argv[-1] != HEAD)
        )
        out = dict[tuple[str, ...], str](
            {
                ("git", "remote", "get-url"): self.origin,
                ("git", "rev-parse", "--show-toplevel"): self.top,
                ("git", "rev-parse", "--path-format=absolute"): "/home/me/dev/repo/.git",
                ("bash", str(stack.WT_SCRIPT), "root"): ROOT,
                ("git", "status", "--porcelain"): self.status,
            }
        ).get(tuple(argv[:3])) or dict[tuple[str, ...], str](
            {
                ("git", "rev-parse"): HEAD,
                ("git", "ls-remote"): self.probe + (f"{self.remote}\trefs/heads/{argv[-1]}" if self.remote else ""),
                ("git", "merge-base"): BASE,
                ("git", "rev-list"): "3",
                ("gh", "api"): self.issues,
            }
        ).get(tuple(argv[:2]), "")
        return subprocess.CompletedProcess(argv, code, stdout=out + "\n", stderr=" boom\n" if code else "")

    def comments(self):
        return [c for c in self.calls if c[:3] == ["gh", "api", COMMENTS] and tuple(c[:3]) not in self.fail]


class ShellPort(FakeSourceControl):
    """Source control fake answering through the shell fake, so failures and call order stay in one log."""

    def _run(self, argv: list[str]) -> str:
        done = stack.shell(argv)
        if done.returncode:
            raise subprocess.CalledProcessError(done.returncode, argv, stderr=done.stderr)
        return done.stdout

    def issues_enabled(self, *, deadline: Deadline) -> bool:
        assert 59 < deadline.remaining <= stack.PORT_SECONDS
        return json.loads(self._run(REPO_READ))["has_issues"]

    def comment(self, reference: ChangeRef, body: str, *, deadline: Deadline) -> Comment:
        assert 59 < deadline.remaining <= stack.PORT_SECONDS
        path = f"repos/{reference.repository}/issues/{reference.number}/comments"
        self._run(["gh", "api", path, "-f", f"body={body}"])
        return Comment(reference, path)


Parked = tuple[Any, ...]


def _slug_checked(ledger, name):
    method = getattr(ledger, name)

    def checked(slug, *args, **kwargs):
        assert slug == "sw"
        return method(slug, *args, **kwargs)

    setattr(ledger, name, checked)


@pytest.fixture
def parked(env, monkeypatch, tmp_path):
    store, ledger, rt = env
    monkeypatch.setenv("HOME", str(tmp_path))
    cli.main(["sw", "create", "--repo", "/repo"])
    seated(store, ledger, rt)
    ledger.rows["a"] = {"id": "a", "title": "Build the parser", "state": "pr", "branch": "eng-a", "lane": "eng"}
    ledger.rows["b"] = {"id": "b", "title": "Write the schema", "state": "done", "branch": "eng-b", "lane": "eng"}
    ledger.rows["t1"].update({"depends_on": ["a", "b"], "branch": "eng-t1", "issue_url": ISSUE})
    ledger.updates = []
    update = ledger.update_task
    ledger.update_task = lambda slug, task, fields, by="swarm", if_state=(), if_match=None: (
        ledger.updates.append((task, fields, by)) or update(slug, task, fields, by, if_state, if_match)
    )
    ledger.comment = lambda slug, task, text, by: ledger.comments.append((slug, task, text, by))
    for name in ("state", "tasks", "comment", "update_task"):
        _slug_checked(ledger, name)
    shell = Shell()
    monkeypatch.setattr(stack, "shell", shell)
    parse = stack.source_control
    monkeypatch.setattr(stack, "source_control", lambda url: (ShellPort(), parse(url)[1]))
    monkeypatch.setattr(stack, "repository_source_control", ShellPort)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    store.memory.add_recap("eng-1@sw", "engineer@a1b2c3-0000", "t1", "an earlier recap", 1)
    (tmp_path / ".agentihooks" / "swarm" / "sw" / "tasks" / "t1").mkdir(parents=True)
    (tmp_path / ".agentihooks" / "swarm" / "sw" / "tasks" / "t1" / "progress.md").write_text("- started\n")
    read_first = READ_FIRST + "- recap:eng-1@sw the earlier recap\n- workspace:t1/progress the step log\n"
    doc = tmp_path / "handoff.md"
    doc.write_text(HANDOFF.format(intent="Finish the parser task for the swarm.").replace(READ_FIRST, read_first))
    return store, ledger, rt, shell, doc


def park(doc):
    return cli.main(["sw", "--as", AGENT, "park", str(doc)])


DEPENDENCY_PR = "https://github.com/o/r/pull/42"
REFERENCE = ChangeRef("o/r", 42)


def _state(state: str = "closed", merged: bool = False, base: str = "dev") -> ChangeState:
    return ChangeState(REFERENCE, state, HEAD, base, merged, DEPENDENCY_PR)


@dataclasses.dataclass
class Refusing:
    raised: BaseException

    def change(self, reference: ChangeRef, *, deadline: object) -> ChangeState:
        raise self.raised


def _port(monkeypatch: pytest.MonkeyPatch, provider: object) -> list[str]:
    asked: list[str] = []

    def source_control(url: str) -> tuple[object, ChangeRef]:
        asked.append(url)
        return provider, REFERENCE

    monkeypatch.setattr(stack, "source_control", source_control)
    return asked


def _refused(parked, capsys, says):
    store, ledger, _, shell, doc = parked
    assert park(doc) == 1
    assert capsys.readouterr().err == f"swarm: {says}\n"
    assert "parked_on" not in ledger.rows["t1"] and "stacked_base" not in ledger.rows["t1"]
    assert [row for row in ledger.comments if row[-1] != dispatcher.AUTHOR] == [] and shell.comments() == []
    assert REMOVE not in shell.calls
    assert store.handoff("sw", "t1") == ""
    assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["working"]


def test_park_refuses_a_task_without_a_recorded_branch(parked, capsys):
    del parked[1].rows["t1"]["branch"]
    _refused(parked, capsys, "the task records no branch; push it and run swarm branch before parking")


def test_park_refuses_a_branch_missing_from_origin(parked: Parked, capsys: pytest.CaptureFixture[str]) -> None:
    parked[3].remote = ""
    _refused(parked, capsys, "branch eng-t1 is not on origin; push it first with git push -u origin eng-t1")
    assert parked[3].calls == [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "rev-list", "--count", "origin/dev..HEAD"],
    ]


def test_park_refuses_a_branch_with_unpushed_commits(parked: Parked, capsys: pytest.CaptureFixture[str]) -> None:
    parked[3].remote = "c" * 40
    _refused(parked, capsys, "the worktree holds commits origin lacks; push eng-t1 first")
    assert parked[3].calls[-1] == ["git", "rev-list", "--count", "origin/dev..HEAD"]


def test_park_accepts_a_synced_branch_beside_a_same_named_diffcheck_branch(parked, capsys):
    parked[3].probe = f"{'c' * 40}\trefs/heads/diffcheck/eng-t1\n"
    assert park(parked[4]) == 0
    assert json.loads(capsys.readouterr().out)["parked_on"] == ["a"]


def test_park_refuses_a_branch_only_a_same_named_diffcheck_branch_carries(parked, capsys):
    parked[3].probe, parked[3].remote = f"{HEAD}\trefs/heads/diffcheck/eng-t1\n", ""
    _refused(parked, capsys, "branch eng-t1 is not on origin; push it first with git push -u origin eng-t1")


def test_park_refuses_a_worktree_with_uncommitted_changes(parked, capsys):
    parked[3].status = " M scripts/x.py"
    _refused(parked, capsys, "the worktree holds uncommitted changes; commit them and push eng-t1 first")
    assert parked[3].calls[-1] == ["git", "status", "--porcelain"]


@pytest.mark.parametrize(
    "top", ["/elsewhere/engineer-a1b2c3-0001", f"{ROOT}/other/engineer-a1b2c3-0001", "/home/me/dev/repo"]
)
def test_park_refuses_a_worktree_outside_the_worktree_script_root(parked, capsys, top):
    parked[3].top = top
    _refused(parked, capsys, f"park and ready remove only a worktree wt.sh new made under {ROOT}; {top} is not one")
    assert parked[3].calls[-3:] == LOCATE


def test_park_refuses_a_task_without_an_issue_where_the_repo_has_issues(parked, capsys):
    parked[1].rows["t1"]["issue_url"] = ""
    _refused(parked, capsys, "the repo has issues; open one and run swarm issue before parking")
    assert parked[3].calls[-1] == REPO_READ


def test_park_refuses_an_unreadable_answer_on_issues(parked, capsys):
    parked[1].rows["t1"]["issue_url"] = ""
    parked[3].issues = "{}"
    _refused(parked, capsys, "cannot tell whether the repo has issues: 'has_issues'")


@pytest.mark.parametrize(
    ("failing", "says"),
    [
        (("git", "rev-parse", "HEAD"), "cannot read the worktree head"),
        (("git", "status", "--porcelain"), "cannot inspect the worktree"),
        (("git", "rev-parse", "--show-toplevel"), "cannot locate the worktree"),
        (("git", "rev-parse", "--path-format=absolute"), "cannot locate the repo"),
        (("bash", str(stack.WT_SCRIPT), "root"), "cannot locate the worktree root"),
        (tuple(REPO_READ), "cannot tell whether the repo has issues"),
        (("git", "fetch", "origin"), "cannot fetch eng-a"),
        (("git", "merge-base", "HEAD"), "eng-a shares no history"),
        (("git", "rev-list", "--count"), f"cannot count {BASE}"),
    ],
)
def test_park_refuses_when_a_command_fails(parked, capsys, failing, says):
    if failing == tuple(REPO_READ):
        parked[1].rows["t1"]["issue_url"] = ""
    parked[3].fail = (failing,)
    _refused(parked, capsys, f"{says}: boom")


def test_park_refuses_a_task_with_no_open_dependency(parked, capsys):
    parked[1].rows["a"]["state"] = "done"
    _refused(parked, capsys, "the task has no open dependency to park on; finish it instead")


def _stacked_on_dev(blockers: str) -> list[list[str]]:
    body = f"Parked on branch `eng-t1` until {blockers} is done. Stacked base `{BASE}`. {NOTE}"
    return [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        *LOCATE,
        ["git", "fetch", "origin", "dev"],
        ["git", "merge-base", "HEAD", "origin/dev"],
        ["git", "rev-list", "--count", BASE],
        ["gh", "api", COMMENTS, "-f", f"body={body}"],
        REMOVE,
    ]


def _held_until_done(ledger: Any, parked_on: list[str]) -> None:
    for dep in parked_on:
        ledger.rows[dep].update({"branch": f"eng-{dep}", "state": "pr"})
    assert not task_dependencies.ready(ledger.rows["t1"], ledger.rows)
    for dep in parked_on:
        ledger.rows[dep]["state"] = "done"
    assert task_dependencies.ready(ledger.rows["t1"], ledger.rows)


KIND_FIELDS = {"plan": {"lane": "plan"}, "review": {"lane": "review"}, "workflow": {"workflow": "smoke"}}


@pytest.mark.feature("swarm-park-branchless-dependency-on-dev")
@pytest.mark.parametrize("kind", ledger_kinds.KINDS)
def test_park_stacks_on_dev_when_the_only_open_dependency_is_a_branchless_task_of_any_kind(
    parked: Parked, kind: str
) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"].update({"branch": "", "kind": kind, **KIND_FIELDS.get(kind, {})})
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert shell.calls == _stacked_on_dev("a")
    _held_until_done(ledger, ["a"])


def _branchless_ops(ledger):
    ledger.rows["a"].update({"kind": "ops", "branch": "", "state": "claimed"})


@pytest.mark.feature("swarm-park-branchless-dependency-on-dev")
@pytest.mark.parametrize("kind", [{}, {"kind": "ci"}, {"kind": "plan", "lane": "plan"}])
def test_park_stacks_on_dev_with_a_branchless_code_ci_or_plan_dependency_beside_a_branchless_ops_one(
    parked: Parked, kind: dict[str, str]
) -> None:
    _, ledger, _, shell, doc = parked
    _branchless_ops(ledger)
    ledger.rows["c"] = {"id": "c", "title": "Ship the queue", "state": "claimed", "lane": "eng", **kind}
    ledger.rows["t1"]["depends_on"] = ["a", "b", "c"]
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a", "c"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert shell.calls == _stacked_on_dev("a, c")
    _held_until_done(ledger, ["a", "c"])


@pytest.mark.feature("swarm-park-branchless-dependency-on-dev")
@pytest.mark.parametrize("kind", ["ops", "tune", "troubleshoot", "research"])
def test_park_stacks_on_dev_when_every_open_dependency_is_a_branchless_non_code_task(
    parked: Parked, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    _, ledger, _, shell, doc = parked
    _branchless_ops(ledger)
    ledger.rows["a"]["kind"] = kind
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert shell.calls == _stacked_on_dev("a")
    assert json.loads(capsys.readouterr().out)["stacked_base"] == BASE


@pytest.mark.feature("swarm-park-branchless-dependency-on-dev")
def test_park_stacks_on_dev_when_the_only_open_dependency_is_a_branchless_plan_task(parked: Parked) -> None:
    store, ledger, _, shell, doc = parked
    ledger.rows["a"].update({"kind": "plan", "lane": "plan", "branch": "", "state": "claimed"})
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert shell.calls == _stacked_on_dev("a")
    assert store.handoff("sw", "t1") == doc.read_text()
    assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["finished"]
    _held_until_done(ledger, ["a"])


def test_park_refuses_a_malformed_document(parked, capsys):
    doc = parked[4]
    doc.write_text(doc.read_text().replace("<!-- handoff complete -->", ""))
    found = handoff_check.problems(doc.read_text(), lambda address: True)
    _refused(parked, capsys, handoff_check.refusal(found))


def test_park_refuses_a_missing_document(parked, capsys, tmp_path):
    missing = tmp_path / "gone.md"
    _refused((*parked[:4], missing), capsys, f"cannot read the handoff document {missing}: No such file or directory")


@pytest.mark.parametrize("address", ["recap:eng-1@sw", "workspace:t1/progress"])
def test_park_resolves_read_first_addresses_against_this_swarm(parked, capsys, address):
    doc = parked[4]
    doc.write_text(doc.read_text().replace(address, address.replace("1", "9")))
    assert park(doc) == 1
    assert "does not resolve" in capsys.readouterr().err


def test_park_writes_the_open_dependencies_and_the_stacked_base(parked, capsys):
    _, ledger, _, shell, doc = parked
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert ledger.rows["t1"]["parked_on"] == ["a"] and ledger.rows["t1"]["stacked_base"] == BASE
    body = f"Parked on branch `eng-t1` until a (`eng-a`) merges. Stacked base `{BASE}`. {NOTE}"
    assert shell.calls == [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        *LOCATE,
        ["git", "ls-remote", "--heads", "origin", "eng-a"],
        ["git", "fetch", "origin", "eng-a"],
        ["git", "merge-base", "HEAD", "origin/eng-a"],
        ["git", "rev-list", "--count", BASE],
        ["gh", "api", COMMENTS, "-f", f"body={body}"],
        REMOVE,
    ]
    assert json.loads(capsys.readouterr().out) == {
        "task": "t1",
        "parked_on": ["a"],
        "stacked_base": BASE,
        "parked_repos": [],
        "worktree_removed": TOP,
        "next": "stop now; the task waits on its branch",
    }


def test_a_read_only_task_releases_its_seat_without_a_branch_or_worktree(parked, capsys):
    store, ledger, _, shell, doc = parked
    ledger.rows["t1"].update({"kind": "tune", "branch": "", "issue_url": ""})
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"]}, AGENT) in ledger.updates
    assert ledger.rows["t1"]["parked_on"] == ["a"] and "stacked_base" not in ledger.rows["t1"]
    assert shell.calls == []
    assert ("sw", "t1", stack.READ_ONLY_NOTE.format(names="Build the parser"), AGENT) in ledger.comments
    assert store.handoff("sw", "t1") == doc.read_text()
    assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["finished"]
    assert json.loads(capsys.readouterr().out) == {
        "task": "t1",
        "parked_on": ["a"],
        "worktree_removed": "",
        "next": "stop now; the task waits on its dependencies and the next engineer continues it",
    }


def test_a_read_only_task_with_no_open_dependency_is_refused(parked, capsys):
    ledger = parked[1]
    ledger.rows["t1"].update({"kind": "tune", "branch": ""})
    ledger.rows["a"]["state"] = "done"
    _refused(parked, capsys, "the task waits on no open dependency; finish it, or hand it off for its window")


def test_a_read_only_task_names_each_open_dependency_including_one_missing_from_the_ledger(parked):
    _, ledger, _, _, doc = parked
    ledger.rows["t1"].update({"kind": "tune", "branch": "", "depends_on": ["a", "gone"]})
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a", "gone"]
    note = stack.READ_ONLY_NOTE.format(names="Build the parser and its dependency")
    assert ("sw", "t1", note, AGENT) in ledger.comments


def test_a_read_only_task_names_a_title_the_comment_filter_refuses_only_as_its_dependencies(parked):
    _, ledger, _, _, doc = parked
    ledger.rows["t1"].update({"kind": "tune", "branch": ""})
    ledger.rows["a"]["title"] = "Fix the parser — then the schema"
    assert park(doc) == 0
    assert ("sw", "t1", stack.READ_ONLY_NOTE.format(names="its dependencies"), AGENT) in ledger.comments


def test_a_read_only_task_refuses_a_malformed_document(parked, capsys):
    parked[1].rows["t1"].update({"kind": "tune", "branch": ""})
    doc = parked[4]
    doc.write_text(doc.read_text().replace("<!-- handoff complete -->", ""))
    found = handoff_check.problems(doc.read_text(), lambda address: True)
    _refused(parked, capsys, handoff_check.refusal(found))


@pytest.mark.feature("swarm-park-commit-dependency")
@pytest.mark.parametrize("repo", [None, "https://github.com/o/other"])
def test_park_accepts_an_open_dependency_merged_into_dev_after_its_branch_is_deleted(parked, monkeypatch, repo):
    _, ledger, _, shell, doc = parked
    dependency_pr = "https://github.com/o/r/pull/42"
    ledger.rows["a"].update({"pr_url": dependency_pr, "branch_repo": repo})

    asked = _port(monkeypatch, FakeSourceControl(answers={"change": _state(merged=True)}))

    def merged_dependency(argv):
        result = shell(argv)
        if argv == ["git", "fetch", "origin", "eng-a"]:
            return subprocess.CompletedProcess(argv, 1, "", "remote branch deleted")
        return result

    monkeypatch.setattr(stack, "shell", merged_dependency)
    assert park(doc) == 0
    assert ledger.rows["a"]["state"] == "pr"
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.rows["t1"]["stacked_base"] == BASE
    assert ["git", "fetch", "origin", "dev"] in shell.calls
    assert ["git", "merge-base", "HEAD", "origin/dev"] in shell.calls
    assert ["git", "fetch", "origin", "eng-a"] not in shell.calls
    assert ["git", "fetch", "--", repo, "eng-a"] not in shell.calls
    assert asked == [dependency_pr, ISSUE]


@pytest.mark.feature("swarm-park-commit-dependency")
@pytest.mark.parametrize(
    "pull",
    [
        _state("open", merged=False),
        _state("closed", merged=False),
        _state("closed", merged=True, base="main"),
    ],
)
def test_park_keeps_the_dependency_branch_until_its_pull_request_merges_into_dev(parked, monkeypatch, pull):
    _, ledger, _, shell, doc = parked
    ledger.rows["a"]["pr_url"] = "https://github.com/o/r/pull/42"
    _port(monkeypatch, FakeSourceControl(answers={"change": pull}))
    assert park(doc) == 0
    assert ["git", "fetch", "origin", "eng-a"] in shell.calls
    assert ["git", "merge-base", "HEAD", "origin/eng-a"] in shell.calls
    assert ["git", "fetch", "origin", "dev"] not in shell.calls


DEPENDENCY_COMMIT = f"https://github.com/o/r/commit/{'d' * 40}"


def _dev_answers(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    def rest(path: str, run: object) -> dict[str, Any]:
        if not status:
            raise SwarmError("gh: timed out")
        return {"status": status} if "/compare/" in path else {"commit": {"message": "Land the parser"}}

    monkeypatch.setattr(ledger_events.merge_queue, "rest", rest)


@pytest.mark.feature("swarm-park-commit-dependency")
@pytest.mark.parametrize("status", ["ahead", "identical"])
def test_park_stacks_on_dev_when_the_commit_an_open_dependency_landed_by_is_on_dev(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"]["pr_url"] = DEPENDENCY_COMMIT
    _dev_answers(monkeypatch, status)
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a"] and ledger.rows["t1"]["stacked_base"] == BASE
    assert ["git", "merge-base", "HEAD", "origin/dev"] in shell.calls
    assert ["git", "fetch", "origin", "eng-a"] not in shell.calls


@pytest.mark.feature("swarm-park-commit-dependency")
@pytest.mark.parametrize("status", ["diverged", "behind"])
def test_park_keeps_the_dependency_branch_while_its_commit_is_not_on_dev(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"]["pr_url"] = DEPENDENCY_COMMIT
    _dev_answers(monkeypatch, status)
    assert park(doc) == 0
    assert ["git", "merge-base", "HEAD", "origin/eng-a"] in shell.calls
    assert ["git", "fetch", "origin", "dev"] not in shell.calls


@pytest.mark.feature("swarm-park-commit-dependency")
def test_park_refuses_when_github_gives_no_answer_for_the_dependency_commit(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parked[1].rows["a"]["pr_url"] = DEPENDENCY_COMMIT
    _dev_answers(monkeypatch, "")
    says = f"cannot read the dependency commit {DEPENDENCY_COMMIT} from GitHub; run swarm park again when it answers"
    _refused(parked, capsys, says)


@pytest.mark.feature("swarm-park-commit-dependency")
@pytest.mark.parametrize("answer", ["", "Land the parser", None])
def test_the_fresh_check_fails_once_every_commit_is_judged_alike(
    monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    check = fresh_proof.CHECKS["swarm-park-commit-link"]
    assert check is park_commit_link.judged and check()
    monkeypatch.setattr(ledger_events, "landed", lambda url: answer)
    assert not check()


@pytest.mark.feature("swarm-park-after-landing")
@pytest.mark.parametrize("published", [None, True])
def test_the_fresh_check_detects_an_incorrect_dev_only_publication_guard(
    monkeypatch: pytest.MonkeyPatch, published: bool | None
) -> None:
    check = fresh_proof.CHECKS["swarm-park-commit-link"]
    assert check()
    monkeypatch.setattr(stack, "_published", lambda git, remote: published)
    assert not check()


@pytest.mark.feature("swarm-park-after-landing")
@pytest.mark.parametrize("named", [False, True])
def test_the_fresh_check_fails_once_a_landing_is_not_found_by_the_task_it_names(
    monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    check = fresh_proof.CHECKS["swarm-park-commit-link"]
    assert check()
    monkeypatch.setattr(done_gate, "names_task", lambda task, message, repository: named)
    assert not check()


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (ValueError("Expecting value: line 1 column 1 (char 0)"), "Expecting value: line 1 column 1 (char 0)"),
        (KeyError("state"), "'state'"),
        (TimeoutError("tool deadline expired"), "tool deadline expired"),
        (subprocess.TimeoutExpired(["gh"], 60), "Command '['gh']' timed out after 60 seconds"),
        (OSError("gh missing"), "gh missing"),
    ],
)
def test_park_refuses_unreadable_dependency_pull_request_state(
    parked: tuple,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raised: BaseException,
    error: str,
) -> None:
    _, ledger, _, shell, _ = parked
    ledger.rows["a"]["pr_url"] = "https://github.com/o/r/pull/42"
    _port(monkeypatch, Refusing(raised))
    _refused(parked, capsys, f"cannot read the dependency pull request: {error}")
    assert ["git", "fetch", "origin", "dev"] not in shell.calls


def test_park_refuses_when_the_dependency_pull_request_cannot_be_read(
    parked: tuple, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, _, _ = parked
    ledger.rows["a"]["pr_url"] = "https://github.com/o/r/pull/42"
    _port(monkeypatch, Refusing(subprocess.CalledProcessError(1, ["gh"], stderr=" boom\n")))
    _refused(parked, capsys, "cannot read the dependency pull request: boom")


def test_park_refuses_when_the_dependency_pull_request_read_names_no_stderr(
    parked: tuple, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, _, _ = parked
    ledger.rows["a"]["pr_url"] = "https://github.com/o/r/pull/42"
    _port(monkeypatch, Refusing(subprocess.CalledProcessError(1, ["gh"])))
    _refused(parked, capsys, "cannot read the dependency pull request: ")


@pytest.mark.parametrize(
    ("url", "repository", "number"),
    [
        ("https://github.com/o/r/pull/42", "o/r", 42),
        ("https://github.com/owner/project/issues/7", "owner/project", 7),
        ("https://github.com/owner/project/pull/9/files", "owner/project", 9),
    ],
)
def test_source_control_names_the_github_port_and_the_change_a_url_names(
    url: str, repository: str, number: int
) -> None:
    from pathlib import Path

    from scripts.tick.adapters.github import GitHubSourceControl
    from scripts.tick.ports.source_control import ChangeRef

    provider, reference = stack.source_control(url)
    assert reference == ChangeRef(repository, number)
    assert provider == GitHubSourceControl(repository, Path.cwd(), "dev")


def test_login_source_control_is_the_github_port_bound_to_no_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.tick.adapters.github import GitHubSourceControl

    monkeypatch.chdir(tmp_path)
    assert stack.login_source_control() == GitHubSourceControl("", tmp_path, "dev")


def test_repository_source_control_is_the_github_port_of_the_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.tick.adapters.github import GitHubSourceControl

    shell = Shell()
    monkeypatch.setattr(stack, "shell", shell)
    monkeypatch.chdir(tmp_path)
    assert stack.repository_source_control() == GitHubSourceControl("o/r", tmp_path, "dev")
    assert shell.calls == [["git", "remote", "get-url", "origin"]]
    monkeypatch.setattr(shell, "fail", (("git", "remote", "get-url"),))
    with pytest.raises(SwarmError, match="^cannot read the repo origin: boom$"):
        stack.repository_source_control()


def test_origin_source_control_is_the_github_port_of_a_checkout_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.tick.adapters.github import GitHubSourceControl

    calls: list[list[str]] = []

    def origin(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="git@github.com:O/r.git\n", stderr="")

    monkeypatch.setattr(stack, "shell", origin)
    assert stack.origin_source_control(tmp_path) == GitHubSourceControl("o/r", tmp_path, "dev")
    assert calls == [["git", "-C", str(tmp_path), "remote", "get-url", "origin"]]


@pytest.mark.feature("refresh-job-no-checkout")
def test_located_source_control_reads_a_named_repository_from_here_and_a_path_from_its_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.tick.adapters.github import GitHubSourceControl

    monkeypatch.setattr(stack, "origin_key", {str(tmp_path / "checkout"): "github.com/o/checkout"}.__getitem__)
    monkeypatch.chdir(tmp_path)
    assert stack.located_source_control("o/r") == GitHubSourceControl("o/r", tmp_path, "dev")
    assert stack.located_source_control(str(tmp_path / "checkout")) == GitHubSourceControl(
        "o/checkout", tmp_path / "checkout", "dev"
    )


def test_a_port_refusal_reports_the_provider_output_else_the_exception_text() -> None:
    assert stack.refusal(subprocess.CalledProcessError(1, [], stderr=" no such issue\n")) == "no such issue"
    assert stack.refusal(subprocess.CalledProcessError(1, [])) == ""
    assert stack.refusal(TimeoutError("tool deadline expired")) == "tool deadline expired"
    assert stack.PORT_ERRORS == (OSError, subprocess.SubprocessError, TimeoutError, ValueError, KeyError)


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/o/r/pull/42",
        "git@github.com:o/r.git",
        "https://ghe.example/o/r/pull/42",
        "https://github.com/o/r",
    ],
)
def test_change_refuses_a_url_that_names_no_github_change(url: str) -> None:
    with pytest.raises(SwarmError, match="^refused: ") as refused:
        stack.change(url, "refused")
    if not url.startswith(stack.GITHUB):
        assert str(refused.value) == f"refused: {url} is not a GitHub pull request or issue url"


@pytest.mark.usefixtures("frozen_deadlines")
def test_change_reads_through_the_port_inside_its_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _state(merged=True)
    provider = FakeSourceControl(answers={"change": state})
    monkeypatch.setattr(stack, "source_control", lambda url: (provider, REFERENCE) if url == DEPENDENCY_PR else None)
    assert stack.change(DEPENDENCY_PR, "refused") is state
    [call] = provider.calls
    assert (call.operation, call.args) == ("change", (REFERENCE,))
    assert call.deadline.remaining == stack.PORT_SECONDS
    assert stack.PORT_SECONDS == 60.0


@pytest.mark.parametrize("merged_before_stop", [False, True])
def test_a_stop_after_park_passes_the_claim_stop_gate(parked, tmp_path, merged_before_stop):
    store, ledger, _, _, doc = parked
    ledger.rows["t1"].update({"state": "claimed", "claimed_by": AGENT, "pr_url": ""})
    gate = ClaimStop(connect=lambda: store, ledger=lambda: ledger, github=lambda url: None, now=lambda: NOW)
    who = Who(name=AGENT, swarm="sw", lane="eng", task="t1")

    def stop():
        return gate.decide(Call(""), who, Verdicts("sw", gate.name, tmp_path))

    assert not stop().allowed
    assert park(doc) == 0
    if merged_before_stop:
        ledger.rows["a"]["state"] = "done"
    assert stop() == Decision()
    assert ledger.rows["t1"]["state"] == "claimed"


def test_park_removes_the_worktree_only_after_the_seat_is_handed_off(parked, monkeypatch):
    store, _, _, shell, doc = parked

    def answer(argv):
        if argv == REMOVE:
            assert store.handoff("sw", "t1") == doc.read_text()
            assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["finished"]
        return shell(argv)

    monkeypatch.setattr(stack, "shell", answer)
    assert park(doc) == 0
    assert shell.calls[-1] == REMOVE


def test_park_reports_a_worktree_it_could_not_remove_after_parking(parked, capsys):
    store, ledger, _, shell, doc = parked
    shell.fail = (tuple(REMOVE[:3]),)
    assert park(doc) == 1
    assert capsys.readouterr().err == (
        f"swarm: the task is parked and its seat handed off, but wt.sh done could not remove {TOP}: boom\n"
    )
    calls = len(shell.calls)
    assert park(doc) == 1
    assert capsys.readouterr().err == (
        f"swarm: {AGENT} already handed off its seat; remove a leftover worktree with wt.sh done\n"
    )
    assert len(shell.calls) == calls and len(transfers.list_transfers(store, "sw")) == 1
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert store.handoff("sw", "t1") == doc.read_text()


def test_the_worktree_script_ships_with_the_package():
    assert stack.WT_SCRIPT.is_file()
    assert stack.WT_SCRIPT.parts[-5:] == ("package", "skills", "worktree", "scripts", "wt.sh")


def test_park_comments_the_ledger_task_naming_the_blocker_in_plain_words(parked):
    _, ledger, _, _, doc = parked
    assert park(doc) == 0
    assert ledger.comments == [("sw", "t1", f"Parked on its branch until Build the parser is done. {NOTE}", AGENT)]


def test_park_stacks_on_the_deepest_of_several_dependency_branches(parked, monkeypatch):
    _, ledger, _, shell, doc = parked
    ledger.rows["b"]["state"] = "claimed"
    ledger.rows["c"] = {"id": "c", "title": "Ship it", "state": "pr", "done": True, "branch": "eng-c"}
    ledger.rows["t1"]["depends_on"] = ["a", "b", "gone", "c"]
    bases = {"origin/eng-a": "2" * 40, "origin/eng-b": "1" * 40}
    counts = {"2" * 40: "4", "1" * 40: "9"}

    def answer(argv):
        if argv[:2] == ["git", "merge-base"]:
            return subprocess.CompletedProcess(argv, 0, stdout=bases[argv[-1]] + "\n", stderr="")
        if argv[:2] == ["git", "rev-list"]:
            return subprocess.CompletedProcess(argv, 0, stdout=counts[argv[-1]] + "\n", stderr="")
        return shell(argv)

    monkeypatch.setattr(stack, "shell", answer)
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a", "b", "gone"]
    assert ledger.rows["t1"]["stacked_base"] == "1" * 40
    [comment] = shell.comments()
    body = f"Parked on branch `eng-t1` until a (`eng-a`), b (`eng-b`), gone merges. Stacked base `{'1' * 40}`. {NOTE}"
    assert comment[-1] == f"body={body}"
    note = f"Parked on its branch until Build the parser and Write the schema and its dependency is done. {NOTE}"
    assert ledger.comments == [("sw", "t1", note, AGENT)]


OTHER = "https://github.com/o/bundle"


@pytest.mark.feature("swarm-park-foreign-dependency-no-fetch")
@pytest.mark.parametrize("other", [OTHER, "git@github.com:O/bundle.git", "/srv/docs.git"])
def test_park_records_a_dependency_in_another_repository_without_fetching_its_branch(
    parked: Parked, capsys: pytest.CaptureFixture[str], other: str
) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"]["branch_repo"] = other
    shell.fail = (("git", "fetch", "--"),)
    assert park(doc) == 0
    fields = {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": [other]}
    assert ("t1", fields, AGENT) in ledger.updates
    assert ledger.rows["t1"]["parked_repos"] == [other]
    body = f"Parked on branch `eng-t1` until a (`eng-a` in {other}) merges. Stacked base `{BASE}`. {NOTE}"
    assert shell.calls == [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        *LOCATE,
        ["git", "remote", "get-url", "origin"],
        ["git", "fetch", "origin", "dev"],
        ["git", "merge-base", "HEAD", "origin/dev"],
        ["git", "rev-list", "--count", BASE],
        ["gh", "api", COMMENTS, "-f", f"body={body}"],
        REMOVE,
    ]
    assert json.loads(capsys.readouterr().out)["parked_repos"] == [other]


@pytest.mark.parametrize(
    "repo", ["git@github.com:o/r.git", "https://github.com/O/R/", "ssh://git@github.com/o/r", "https://github.com/o/r"]
)
def test_park_fetches_a_dependency_in_the_same_repository_from_origin(parked, repo):
    _, ledger, _, shell, doc = parked
    ledger.rows["a"]["branch_repo"] = repo
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": BASE, "parked_repos": []}, AGENT) in ledger.updates
    assert ledger.rows["t1"]["parked_repos"] == []
    assert ["git", "remote", "get-url", "origin"] in shell.calls
    assert ["git", "fetch", "origin", "eng-a"] in shell.calls
    assert ["git", "merge-base", "HEAD", "origin/eng-a"] in shell.calls
    [comment] = shell.comments()
    assert "a (`eng-a`) merges" in comment[-1]


def test_park_names_each_other_repository_once_in_dependency_order(parked: Parked) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["b"].update({"state": "claimed", "branch_repo": "git@github.com:O/bundle.git"})
    ledger.rows["c"] = {"id": "c", "title": "Docs", "state": "pr", "branch": "eng-c", "branch_repo": "/srv/docs.git"}
    ledger.rows["d"] = {"id": "d", "title": "Plan", "state": "pr", "branch": "", "branch_repo": "/srv/plan.git"}
    ledger.rows["a"]["branch_repo"] = OTHER
    ledger.rows["t1"]["depends_on"] = ["a", "b", "c", "d"]
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a", "b", "c", "d"]
    assert ledger.rows["t1"]["parked_repos"] == [OTHER, "/srv/docs.git"]
    assert shell.calls.count(["git", "remote", "get-url", "origin"]) == 1
    assert [c for c in shell.calls if c[:3] == ["git", "fetch", "--"]] == []


def test_park_reads_no_origin_url_when_no_dependency_records_a_repository(parked):
    _, ledger, _, shell, doc = parked
    ledger.rows["b"].update({"state": "claimed", "branch": "", "branch_repo": OTHER})
    assert park(doc) == 0
    assert ["git", "remote", "get-url", "origin"] not in shell.calls
    assert ledger.rows["t1"]["parked_repos"] == []


ANTONCORE = "https://github.com/o/antoncore"
CHECKOUT = "/home/me/dev/antoncore"


def _antoncore_dependency(parked, monkeypatch, origin):
    _, ledger, _, shell, _ = parked
    ledger.rows["a"].update({"branch_repo": ANTONCORE, "repository_branches": {CHECKOUT: "eng-a"}})

    def answer(argv):
        if argv == ["git", "-C", CHECKOUT, "remote", "get-url", "origin"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{origin}\n", stderr="")
        return shell(argv)

    monkeypatch.setattr(stack, "shell", answer)


@pytest.mark.feature("swarm-park-foreign-dependency-no-fetch")
@pytest.mark.parametrize(
    "origin", ["git@github.com:O/antoncore.git", "https://github.com/o/antoncore", "git@github.com:o/bundle.git", ""]
)
def test_park_on_an_antoncore_dependency_fetches_nothing_through_its_checkout_or_url(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    _, ledger, _, shell, doc = parked
    _antoncore_dependency(parked, monkeypatch, origin)
    shell.fail = (("git", "-C", CHECKOUT), ("git", "fetch", "--"))
    assert park(doc) == 0
    assert [c for c in shell.calls if c[:2] == ["git", "-C"] or c[:3] == ["git", "fetch", "--"]] == []
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.rows["t1"]["stacked_base"] == BASE
    assert ledger.rows["t1"]["parked_repos"] == [ANTONCORE]


MISSING_REF = "fatal: couldn't find remote ref eng-a"
DEV = "d" * 40
UNCLAIMED = {"state": "open", "claimed_by": ""}
DEPENDENCY_PROBE = ["git", "ls-remote", "--heads", "origin", "eng-a"]


def _origin_lacks_eng_a(
    shell: Shell, probe_code: int = 0, listed: str = "\n"
) -> Callable[[list[str]], subprocess.CompletedProcess[str]]:
    def answer(argv: list[str]) -> subprocess.CompletedProcess[str]:
        done = shell(argv)
        if argv == DEPENDENCY_PROBE:
            return subprocess.CompletedProcess(argv, probe_code, stdout=listed, stderr=" boom\n" if probe_code else "")
        if argv == ["git", "fetch", "origin", "eng-a"]:
            return subprocess.CompletedProcess(argv, 128, stdout="", stderr=f"{MISSING_REF}\n")
        if argv == ["git", "merge-base", "HEAD", "origin/dev"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{DEV}\n", stderr="")
        return done

    return answer


DEPENDENCY_STATES = [
    {"state": "pr"},
    {"state": "claimed", "claimed_by": "engineer@a1b2c3-0002"},
    {"state": "open", "claimed_by": "engineer@a1b2c3-0002"},
    UNCLAIMED,
]


@pytest.mark.feature("swarm-park-unpushed-dependency-on-dev")
@pytest.mark.parametrize("fields", DEPENDENCY_STATES)
@pytest.mark.parametrize("listed", ["\n", f"{'c' * 40}\trefs/heads/diffcheck/eng-a\n"])
def test_park_stacks_on_dev_when_a_dependency_records_a_branch_origin_lacks(
    parked: Parked,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fields: dict[str, str],
    listed: str,
) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"].update(fields)
    monkeypatch.setattr(stack, "shell", _origin_lacks_eng_a(shell, listed=listed))
    assert park(doc) == 0
    assert ("t1", {"parked_on": ["a"], "stacked_base": DEV, "parked_repos": []}, AGENT) in ledger.updates
    assert ledger.rows["t1"]["parked_on"] == ["a"] and ledger.rows["t1"]["stacked_base"] == DEV
    body = f"Parked on branch `eng-t1` until a (`eng-a`) merges. Stacked base `{DEV}`. {NOTE}"
    assert shell.calls == [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        *LOCATE,
        DEPENDENCY_PROBE,
        ["git", "fetch", "origin", "dev"],
        ["git", "merge-base", "HEAD", "origin/dev"],
        ["git", "rev-list", "--count", DEV],
        ["gh", "api", COMMENTS, "-f", f"body={body}"],
        REMOVE,
    ]
    assert json.loads(capsys.readouterr().out)["stacked_base"] == DEV


@pytest.mark.feature("swarm-park-unpushed-dependency-on-dev")
def test_park_keeps_the_dependency_base_when_origin_holds_an_unclaimed_dependency_branch(parked: Parked) -> None:
    _, ledger, _, shell, doc = parked
    ledger.rows["a"].update(UNCLAIMED)
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a"] and ledger.rows["t1"]["stacked_base"] == BASE
    body = f"Parked on branch `eng-t1` until a (`eng-a`) merges. Stacked base `{BASE}`. {NOTE}"
    assert shell.calls == [
        ["git", "ls-remote", "--heads", "origin", "eng-t1"],
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        *LOCATE,
        DEPENDENCY_PROBE,
        ["git", "fetch", "origin", "eng-a"],
        ["git", "merge-base", "HEAD", "origin/eng-a"],
        ["git", "rev-list", "--count", BASE],
        ["gh", "api", COMMENTS, "-f", f"body={body}"],
        REMOVE,
    ]


@pytest.mark.feature("swarm-park-unpushed-dependency-on-dev")
@pytest.mark.parametrize("fields", DEPENDENCY_STATES)
def test_park_refuses_a_missing_dependency_branch_when_the_origin_probe_gets_no_answer(
    parked: Parked,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fields: dict[str, str],
) -> None:
    _, ledger, _, shell, _ = parked
    ledger.rows["a"].update(fields)
    monkeypatch.setattr(stack, "shell", _origin_lacks_eng_a(shell, 128))
    _refused(parked, capsys, f"cannot fetch eng-a: {MISSING_REF}")
    assert DEPENDENCY_PROBE in shell.calls
    assert ["git", "fetch", "origin", "dev"] not in shell.calls


UNVERIFIED = "Host key verification failed.\nfatal: Could not read from remote repository."
KEY_REFUSED = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository."
PROMPTLESS = ["env", "GIT_TERMINAL_PROMPT=0"]


def _ssh_refused(shell, refused, inner=None, stderr=UNVERIFIED):
    def answer(argv):
        if argv in refused:
            shell.calls.append(argv)
            return subprocess.CompletedProcess(argv, 128, stdout="", stderr=stderr)
        return (inner or shell)(argv)

    return answer


@pytest.mark.parametrize("stderr", [UNVERIFIED, KEY_REFUSED])
def test_park_fetches_a_same_repository_dependency_over_https_when_origin_is_unverified(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    _, ledger, _, shell, doc = parked
    monkeypatch.setattr(stack, "shell", _ssh_refused(shell, [["git", "fetch", "origin", "eng-a"]], stderr=stderr))
    assert park(doc) == 0
    refspec = "+refs/heads/eng-a:refs/remotes/origin/eng-a"
    assert [*PROMPTLESS, "git", "fetch", "--", "https://github.com/O/r.git", refspec] in shell.calls
    assert ["git", "merge-base", "HEAD", "origin/eng-a"] in shell.calls


ORIGIN_RETRY = [
    *PROMPTLESS,
    "git",
    "fetch",
    "--",
    "https://github.com/O/r.git",
    "+refs/heads/eng-a:refs/remotes/origin/eng-a",
]


def test_park_refuses_naming_both_errors_when_the_https_retry_fails(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, shell, doc = parked
    monkeypatch.setattr(stack, "shell", _ssh_refused(shell, [["git", "fetch", "origin", "eng-a"]]))
    shell.fail = (tuple(ORIGIN_RETRY[:3]),)
    assert park(doc) == 1
    says = f"swarm: cannot fetch eng-a: {UNVERIFIED}; over https://github.com/O/r.git: boom\n"
    assert capsys.readouterr().err == says
    assert ORIGIN_RETRY in shell.calls
    assert "parked_on" not in ledger.rows["t1"]


def test_park_names_the_ssh_error_when_the_https_retry_cannot_run(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, shell, doc = parked
    inner = _ssh_refused(shell, [["git", "fetch", "origin", "eng-a"]])

    def answer(argv):
        if argv[:2] == PROMPTLESS:
            raise SwarmError("env GIT_TERMINAL_PROMPT=0 could not run: timed out")
        return inner(argv)

    monkeypatch.setattr(stack, "shell", answer)
    assert park(doc) == 1
    says = (
        f"swarm: cannot fetch eng-a: {UNVERIFIED}; "
        "over https://github.com/O/r.git: env GIT_TERMINAL_PROMPT=0 could not run: timed out\n"
    )
    assert capsys.readouterr().err == says
    assert "parked_on" not in ledger.rows["t1"]


def test_park_names_the_ssh_error_when_the_origin_url_cannot_be_read(parked, monkeypatch, capsys):
    _, ledger, _, shell, doc = parked
    inner = _ssh_refused(shell, [["git", "fetch", "origin", "eng-a"]])

    def answer(argv):
        if argv == ["git", "remote", "get-url", "origin"]:
            raise SwarmError("git remote could not run: timed out")
        return inner(argv)

    monkeypatch.setattr(stack, "shell", answer)
    assert park(doc) == 1
    assert capsys.readouterr().err == f"swarm: cannot fetch eng-a: {UNVERIFIED}; git remote could not run: timed out\n"
    assert [c for c in shell.calls if c[:2] == PROMPTLESS] == []


def test_park_refuses_an_unverified_fetch_from_an_origin_with_no_https_form(
    parked: Parked, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, shell, doc = parked
    shell.origin = "https://github.com/o/r"
    monkeypatch.setattr(stack, "shell", _ssh_refused(shell, [["git", "fetch", "origin", "eng-a"]]))
    assert park(doc) == 1
    assert capsys.readouterr().err == f"swarm: cannot fetch eng-a: {UNVERIFIED}\n"
    assert [c for c in shell.calls if c[:2] == PROMPTLESS] == []


def test_park_never_retries_over_https_when_the_ssh_failure_is_not_verification(
    parked: Parked, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger, _, shell, doc = parked
    shell.fail = (("git", "fetch", "origin"),)
    _refused(parked, capsys, "cannot fetch eng-a: boom")
    assert [c for c in shell.calls if c[:2] == PROMPTLESS] == []


@pytest.mark.parametrize(
    ("url", "https"),
    [
        ("git@github.com:O/bundle.git", "https://github.com/O/bundle.git"),
        ("ssh://git@github.com/O/bundle", "https://github.com/O/bundle"),
        ("ssh://git@github.com:22/O/bundle.git", "https://github.com/O/bundle.git"),
        ("https://github.com/O/bundle", ""),
        ("/srv/repos/docs.git", ""),
        ("./a:b/docs.git", ""),
        ("file:///srv/docs.git", ""),
        ("git+ssh://git@github.com/O/bundle", "https://github.com/O/bundle"),
        ("ssh://git@github.com/O/r://x", "https://github.com/O/r://x"),
        ("git@github.com:O/a:b.git", "https://github.com/O/a:b.git"),
        ("git@github.com:/O/bundle.git/", "https://github.com/O/bundle.git/"),
        ("deploy@ops@github.com:O/bundle.git", "https://github.com/O/bundle.git"),
        ("ssh://deploy@ops@github.com/O/bundle", "https://github.com/O/bundle"),
        ("git@github.com:Xen/bundle.git", "https://github.com/Xen/bundle.git"),
        ("ssh://git@github.com", ""),
        ("git@github.com:", ""),
    ],
)
def test_https_url_maps_only_ssh_addresses(url, https):
    assert stack.https_url(url) == https


LONG = "Teach the ledger server to keep every agent status comment short enough for the operator to read at once"


def test_park_keeps_the_ledger_note_within_the_comment_limit_for_three_long_titled_dependencies(parked):
    _, ledger, _, _, doc = parked
    for name in ("a", "b", "c"):
        ledger.rows[name] = {"id": name, "title": f"{LONG} part {name}", "state": "pr", "branch": f"eng-{name}"}
    ledger.rows["t1"]["depends_on"] = ["a", "b", "c"]
    assert park(doc) == 0
    note = f"Parked on its branch until every open dependency is done. {NOTE}"
    assert ledger.comments == [("sw", "t1", note, AGENT)]
    assert ledger_comments.problems(note, "comment") == []


def test_park_names_a_title_the_comment_filter_refuses_only_as_an_open_dependency(parked):
    _, ledger, _, _, doc = parked
    ledger.rows["a"]["title"] = "Fix the parser — then the schema"
    assert park(doc) == 0
    assert ledger.comments == [("sw", "t1", f"Parked on its branch until every open dependency is done. {NOTE}", AGENT)]


def test_park_writes_the_ledger_note_before_the_issue_comment_and_the_task_update(parked, monkeypatch, capsys):
    store, ledger, _, shell, doc = parked
    note = ("sw", "t1", f"Parked on its branch until Build the parser is done. {NOTE}", AGENT)
    seen = []

    def answer(argv):
        if argv[:3] == ["gh", "api", COMMENTS]:
            seen.append((list(ledger.comments), list(ledger.updates)))
        return shell(argv)

    def amend(slug, task, text, by):
        if ledger.comments[-1:] != [(slug, task, text, by)]:
            ledger.comments.append((slug, task, text, by))

    monkeypatch.setattr(stack, "shell", answer)
    ledger.comment = amend
    shell.fail = (("gh", "api", COMMENTS),)
    assert park(doc) == 1
    assert capsys.readouterr().err == "swarm: could not comment on the issue: boom\n"
    assert seen == [([note], [])]
    assert "parked_on" not in ledger.rows["t1"] and REMOVE not in shell.calls
    assert store.handoff("sw", "t1") == ""
    assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["working"]
    shell.fail = ()
    assert park(doc) == 0
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.comments == [note]


@pytest.mark.parametrize(
    ("failing", "says"),
    [
        (("git", "remote", "get-url"), "cannot read the origin url"),
        (("git", "fetch", "origin"), "cannot fetch dev"),
        (("git", "merge-base", "HEAD"), "the task shares no history with dev"),
        (("git", "rev-list", "--count"), f"cannot count {BASE}"),
    ],
)
def test_park_on_another_repository_refuses_when_a_command_fails(
    parked: Parked, capsys: pytest.CaptureFixture[str], failing: tuple[str, ...], says: str
) -> None:
    parked[1].rows["a"]["branch_repo"] = OTHER
    parked[3].fail = (failing,)
    _refused(parked, capsys, f"{says}: boom")


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("git@github.com:The-Cloud-Clockwork/agentihooks.git", "github.com/the-cloud-clockwork/agentihooks"),
        ("https://github.com/the-cloud-clockwork/agentihooks", "github.com/the-cloud-clockwork/agentihooks"),
        ("ssh://git@github.com/o/r.git/", "github.com/o/r"),
        ("/srv/repos/docs.git", "/srv/repos/docs"),
        ("/srv/repos/docs.git/", "/srv/repos/docs"),
        ("/srv/Repos/Docs.git", "/srv/Repos/Docs"),
        ("https://github.com/o/gist.git", "github.com/o/gist"),
        ("git@github.com:o/digit", "github.com/o/digit"),
        ("https://github.com/o/r?u=ssh://x", "github.com/o/r?u=ssh://x"),
        ("/srv/A:b/Repo.git", "/srv/A:b/Repo"),
        ("/srv/REPOX/", "/srv/REPOX"),
        ("https://github.com/o@x/r", "github.com/o@x/r"),
        ("git@host:a:b/r", "host/a:b/r"),
        ("https://github.com/o/REPOX", "github.com/o/repox"),
    ],
)
def test_a_repository_key_ignores_scheme_user_case_and_suffix(url, key):
    assert stack.repo_key(url) == key


@pytest.mark.parametrize(
    ("url", "public"),
    [
        ("https://user:token@github.com/o/r.git", "https://github.com/o/r.git"),
        ("HTTPS://token@github.com/o/r", "HTTPS://github.com/o/r"),
        ("ssh://git@github.com/o/r.git", "ssh://git@github.com/o/r.git"),
        ("ssh://git:secret@host/o/r", "ssh://git@host/o/r"),
        ("ssh://host/o/r", "ssh://host/o/r"),
        ("https://user:p@ss@github.com/o/r", "https://github.com/o/r"),
        ("https://github.com/o@x/r?next=https://h", "https://github.com/o@x/r?next=https://h"),
        ("https://user:tok@github.com/o?next=https://h", "https://github.com/o?next=https://h"),
        ("https://github.com/o/r", "https://github.com/o/r"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("/srv/repos/docs.git", "/srv/repos/docs.git"),
    ],
)
def test_a_public_url_drops_credentials_from_a_scheme_url(url, public):
    assert stack.public_url(url) == public


def test_park_without_issues_skips_the_issue_comment(parked):
    _, ledger, _, shell, doc = parked
    ledger.rows["t1"]["issue_url"] = ""
    shell.issues = json.dumps({"has_issues": False})
    assert park(doc) == 0
    assert shell.comments() == [] and ledger.rows["t1"]["parked_on"] == ["a"]
    assert REPO_READ in shell.calls


def test_park_stores_the_handoff_and_retires_the_agent_so_the_reaped_task_waits(parked):
    store, ledger, rt, _, doc = parked
    text = doc.read_text()
    assert park(doc) == 0
    assert store.handoff("sw", "t1") == text
    assert store.handoff_envelope("sw", "t1")["reason"] == "exit"
    [transfer] = transfers.list_transfers(store, "sw")
    assert (transfer["reason"], transfer["at"], transfer["handoff"]) == ("exit", NOW, text)
    recap = "\n\n".join(f"## {h}\n{handoff_check.section(text, h)}" for h in ("Done", "Stopped at", "Next"))
    assert store.memory.recaps("eng-1@sw")[0] == {"occupant": AGENT, "task": "t1", "text": recap, "at": NOW}
    assert SeatRegistry(store.redis).exit_of(AGENT) == {
        "seat": "eng-1@sw",
        "reason": "handed off its seat",
        "generation": 1,
    }
    assert [a.state for a in store.agents("sw") if a.name == AGENT] == ["finished"]
    assert store.claimant("sw", "t1") == AGENT
    agent_steps._reap("sw", store, ledger, rt, ledger.rows, 1)
    assert [a.name for a in store.agents("sw") if a.name == AGENT] == []
    assert ledger.rows["t1"]["state"] == "open" and ledger.rows["t1"]["parked_on"] == ["a"]
    assert store.handoff("sw", "t1") == text


def test_park_marks_the_next_start_as_after_a_park(parked, capsys):
    store, _, _, _, doc = parked
    assert store_seed.take_restart(store, "sw", "t1") == ""
    assert park(doc) == 0
    assert store_seed.take_restart(store, "sw", "t1") == "park"


def test_a_refused_park_leaves_no_restart_mark(parked, capsys):
    store, ledger, _, _, doc = parked
    del ledger.rows["t1"]["branch"]
    assert park(doc) == 1
    assert store_seed.take_restart(store, "sw", "t1") == ""


def test_shell_runs_with_captured_text_and_a_timeout(monkeypatch):
    seen = []
    done = subprocess.CompletedProcess(["git", "status"], 0, stdout="ok\n", stderr="")
    monkeypatch.setattr(stack.subprocess, "run", lambda argv, **kw: seen.append((argv, kw)) or done)
    assert stack.shell(["git", "status"]) is done
    assert seen == [(["git", "status"], {"capture_output": True, "text": True, "timeout": 60})]


def test_shell_names_a_command_that_could_not_run(monkeypatch):
    def broken(argv, **kw):
        raise OSError("no such program")

    monkeypatch.setattr(stack.subprocess, "run", broken)
    with pytest.raises(SwarmError, match=r"^git status could not run: no such program$"):
        stack.shell(["git", "status", "--short"])


def test_origin_key_reads_the_checkout_origin_and_is_empty_without_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def shell(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[2] == "/bare":
            raise SwarmError("git remote get-url origin failed")
        return subprocess.CompletedProcess(argv, 0, stdout="git@github.com:Org/Repo.git\n", stderr="")

    monkeypatch.setattr(stack, "shell", shell)
    assert stack.origin_key("/repo") == "github.com/org/repo"
    assert stack.origin_key("/bare") == ""


def _git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def stacked_repo(parked, monkeypatch, tmp_path):
    store, ledger, rt, _, doc = parked
    origin = tmp_path / "origin.git"
    repo = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(tmp_path, "init", "-b", "dev", str(repo))
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "core.hooksPath", "/dev/null")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "shared.txt").write_text("original\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "Initial")
    _git(repo, "push", "-u", "origin", "dev")
    _git(repo, "switch", "-c", "blocker")
    (repo / "blocker.txt").write_text("first\n")
    _git(repo, "add", "blocker.txt")
    _git(repo, "commit", "-m", "Blocker first")
    (repo / "blocker.txt").write_text("second\n")
    _git(repo, "commit", "-am", "Blocker second")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-c", "parked")
    (repo / "shared.txt").write_text("task work\n")
    _git(repo, "commit", "-am", "Task work")
    _git(repo, "push", "origin", "parked")
    _git(repo, "switch", "dev")
    _git(repo, "merge", "--squash", "blocker")
    _git(repo, "commit", "-m", "Squash blocker")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "-c", "finisher", "parked")
    ledger.rows["a"]["state"] = "done"
    ledger.rows["t1"].update({"branch": "parked", "stacked_base": base, "parked_on": ["a"]})
    monkeypatch.chdir(repo)
    monkeypatch.setattr(stack, "shell", lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10))
    return store, ledger, repo, base


def restack():
    return cli.main(["sw", "--as", AGENT, "restack"])


def test_restack_after_a_squash_merge_replays_only_task_work(stacked_repo, capsys):
    store, ledger, repo, base = stacked_repo
    agent = store.agents("sw")[0]
    before = _git(repo, "rev-parse", "HEAD")
    assert restack() == 0
    assert _git(repo, "rev-parse", "HEAD") != before
    assert _git(repo, "log", "--format=%s", "origin/dev..HEAD") == "Task work"
    assert _git(repo, "rev-parse", "HEAD^") == _git(repo, "rev-parse", "origin/dev")
    assert (repo / "blocker.txt").read_text() == "second\n"
    assert (repo / "shared.txt").read_text() == "task work\n"
    assert ledger.rows["t1"]["parked_on"] == []
    assert ledger.rows["t1"]["stacked_base"] == base
    assert (
        "t1",
        {
            "parked_on": [],
            "branch": "finisher",
            "branch_repo": str(repo.parent / "origin.git"),
            "repository_branches": {str(repo): "finisher"},
        },
        AGENT,
    ) in ledger.updates
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"task": "t1", "parked_on": []}
    assert store.agents("sw")[0] == agent
    assert not (repo / _git(repo, "rev-parse", "--git-path", "agentihooks-restack.json")).exists()


def test_restack_registers_the_successor_branch_before_returning(stacked_repo):
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"]["repository_branches"] = {"/other/repository": "keep-other", str(repo): "parked"}
    assert restack() == 0
    task = ledger.rows["t1"]
    assert task["branch"] == "finisher"
    assert task["branch_repo"] == str(repo.parent / "origin.git")
    assert task["repository_branches"] == {"/other/repository": "keep-other", str(repo): "finisher"}
    assert task["parked_on"] == []


PULL = "https://github.com/org/repo/pull/7"


def _descends(repo: Path, ancestor: str) -> bool:
    done = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, "HEAD"], timeout=10)
    return done.returncode == 0


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
@pytest.mark.parametrize("lookup", ["github", "port"])
def test_restack_keeps_the_open_pull_request_branch(
    stacked_repo: Parked, monkeypatch: pytest.MonkeyPatch, lookup: str
) -> None:
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"].update({"pr_url": PULL, "repository_branches": {str(repo): "parked"}})
    _git(repo, "fetch", "origin")
    _git(repo, "branch", "--set-upstream-to=origin/parked")
    if lookup == "github":
        monkeypatch.setattr(publish_queue, "open_head", lambda remote, pull: "parked" if pull == PULL else "")
    else:
        pull = ChangeState(ChangeRef("org/repo", 7), "open", "", "", False, PULL, "parked", head_repository="org/repo")
        monkeypatch.setattr(stack, "change", lambda found, refused: pull if found == PULL else None)
    assert restack() == 0
    task = ledger.rows["t1"]
    assert task["branch"] == "parked"
    assert task["branch_repo"] == str(repo.parent / "origin.git")
    assert task["repository_branches"] == {str(repo): "parked"}
    assert task["parked_on"] == []
    assert _git(repo, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/parked"
    assert _descends(repo, "origin/parked")
    assert _descends(repo, "origin/dev")
    assert _git(repo, "diff", "--name-only", "origin/dev", "HEAD") == "shared.txt"
    assert (repo / "blocker.txt").read_text() == "second\n"
    assert (repo / "shared.txt").read_text() == "task work\n"


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
@pytest.mark.parametrize("head", ["", "other"])
def test_restack_without_a_pull_request_on_the_recorded_branch_records_the_successor_branch(
    stacked_repo: Parked, monkeypatch: pytest.MonkeyPatch, head: str
) -> None:
    _, ledger, repo, _ = stacked_repo
    if head:
        ledger.rows["t1"]["pr_url"] = PULL
        monkeypatch.setattr(publish_queue, "open_head", lambda remote, pull: head)
    _git(repo, "fetch", "origin")
    _git(repo, "branch", "--set-upstream-to=origin/parked")
    assert restack() == 0
    task = ledger.rows["t1"]
    assert task["branch"] == "finisher"
    assert task["repository_branches"] == {str(repo): "finisher"}
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "@{upstream}"], capture_output=True).returncode != 0
    assert not _descends(repo, "origin/parked")
    assert _git(repo, "rev-parse", "HEAD^") == _git(repo, "rev-parse", "origin/dev")


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["git", "merge"], "cannot join the pull request branch"),
        (["git", "branch", "--set-upstream-to=origin/parked"], "cannot track the pull request branch"),
    ],
)
def test_restack_reports_a_pull_request_branch_it_cannot_keep(
    stacked_repo: Parked,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    message: str,
) -> None:
    _, ledger, _, _ = stacked_repo
    ledger.rows["t1"]["pr_url"] = PULL
    monkeypatch.setattr(publish_queue, "open_head", lambda remote, pull: "parked")
    real_shell = stack.shell

    def failed(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[: len(command)] == command:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="git failure\n")
        return real_shell(argv)

    monkeypatch.setattr(stack, "shell", failed)
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err == f"swarm: {message}: git failure\n"
    assert ledger.updates == []
    assert ledger.rows["t1"]["parked_on"] == ["a"]


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
@pytest.mark.parametrize("advanced", [True, False])
def test_restack_after_a_conflict_keeps_only_the_pull_request_branch_it_started_from(
    stacked_repo: Parked, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], advanced: bool
) -> None:
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"]["pr_url"] = PULL
    monkeypatch.setattr(publish_queue, "open_head", lambda remote, pull: "parked")
    _git(repo, "switch", "dev")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    assert restack() == 1
    if advanced:
        late = _git(repo, "commit-tree", "parked^{tree}", "-p", "parked", "-m", "Late work")
        _git(repo, "push", "origin", f"{late}:parked")
    (repo / "shared.txt").write_text("resolved task work\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    before = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()

    assert restack() == int(advanced)

    assert (repo / "shared.txt").read_text() == "resolved task work\n"
    if advanced:
        assert capsys.readouterr().err == (
            "swarm: the pull request branch parked changed during the restack; use a worktree cut from it again\n"
        )
        assert _git(repo, "rev-parse", "HEAD") == before
        assert ledger.updates == []
        assert ledger.rows["t1"]["parked_on"] == ["a"]
    else:
        assert _descends(repo, "origin/parked")
        assert ledger.rows["t1"]["branch"] == "parked"
        assert ledger.rows["t1"]["parked_on"] == []


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
def test_restack_retried_after_a_failed_ledger_write_keeps_the_resolved_conflict(
    stacked_repo: Parked, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"]["pr_url"] = PULL
    monkeypatch.setattr(publish_queue, "open_head", lambda remote, pull: "parked")
    _git(repo, "switch", "dev")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    assert restack() == 1
    (repo / "shared.txt").write_text("resolved task work\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    resolved = _git(repo, "rev-parse", "HEAD")
    write = ledger.update_task

    def refused(*args: object, **kwargs: object) -> None:
        raise SwarmError("ledger refused the write")

    monkeypatch.setattr(ledger, "update_task", refused)
    assert restack() == 1
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    monkeypatch.setattr(ledger, "update_task", write)

    assert restack() == 0

    assert _git(repo, "rev-parse", "HEAD^1") == resolved
    assert _git(repo, "rev-parse", "HEAD^2") == _git(repo, "rev-parse", "origin/parked")
    assert (repo / "shared.txt").read_text() == "resolved task work\n"
    assert ledger.rows["t1"]["branch"] == "parked"
    assert ledger.rows["t1"]["parked_on"] == []


def test_restack_finds_a_parked_branch_kept_only_in_the_local_checkout(stacked_repo):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "push", "origin", "--delete", "parked")
    assert _git(repo, "ls-remote", "origin", "refs/heads/parked") == ""
    assert _git(repo, "for-each-ref", "refs/remotes/origin/parked") == ""
    assert restack() == 0
    assert _git(repo, "log", "--format=%s", "origin/dev..HEAD") == "Task work"
    assert _git(repo, "rev-parse", "HEAD^") == _git(repo, "rev-parse", "origin/dev")
    assert ledger.rows["t1"]["parked_on"] == []


def test_restack_refuses_when_the_remote_predecessor_has_work_missing_locally(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    advanced = _git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "New predecessor work")
    _git(repo, "push", "origin", f"{advanced}:parked")
    before = _git(repo, "rev-parse", "HEAD")

    assert restack() == 1

    assert capsys.readouterr().err.endswith(
        "the stacked base is not in this branch; use a worktree cut from the parked branch\n"
    )
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.rows["t1"]["branch"] == "parked"
    assert ledger.updates == []


def test_restack_reports_checkout_lookup_failure_without_changing_task_metadata(stacked_repo, monkeypatch, capsys):
    _, ledger, _, _ = stacked_repo
    real_shell = stack.shell

    def failed(argv):
        if argv == ["git", "rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="git failure\n")
        return real_shell(argv)

    monkeypatch.setattr(stack, "shell", failed)

    assert restack() == 1
    assert capsys.readouterr().err == "swarm: cannot locate the worktree: git failure\n"
    assert ledger.rows["t1"]["branch"] == "parked"
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.updates == []


def test_restack_removes_stacked_commits_even_after_merging_dev(stacked_repo):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "fetch", "origin")
    _git(repo, "merge", "--no-edit", "origin/dev")
    assert "Blocker first" in _git(repo, "log", "--format=%s", "origin/dev..HEAD")
    assert restack() == 0
    assert _git(repo, "log", "--format=%s", "origin/dev..HEAD") == "Task work"
    assert ledger.rows["t1"]["parked_on"] == []


def test_restack_conflict_lists_files_and_keeps_parked_state(stacked_repo, capsys):
    _, ledger, repo, base = stacked_repo
    _git(repo, "switch", "dev")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    capsys.readouterr()
    assert restack() == 1
    assert (
        "\nConflicted files:\nshared.txt\nResolve the files, run git rebase --continue, then run swarm restack again.\n"
        in capsys.readouterr().err
    )
    assert _git(repo, "diff", "--name-only", "--diff-filter=U") == "shared.txt"
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.rows["t1"]["stacked_base"] == base
    assert ledger.updates == []
    saved = json.loads((repo / _git(repo, "rev-parse", "--git-path", "agentihooks-restack.json")).read_text())
    assert saved == {
        "context": ["sw", "t1", "finisher", base],
        "onto": _git(repo, "rev-parse", "origin/dev"),
        "parked": _git(repo, "rev-parse", "origin/parked"),
    }


def _task_repo(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(tmp_path, "init", "-b", "dev", str(repo))
    for key, value in (("user.email", "test@example.invalid"), ("user.name", "Test"), ("core.hooksPath", "/dev/null")):
        _git(repo, "config", key, value)
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "shared.txt").write_text("original\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "commit", "-m", "Initial")
    _git(repo, "push", "-u", "origin", "dev")
    _git(repo, "switch", "-c", "parked")
    (repo / "task.txt").write_text("task work\n")
    _git(repo, "add", "task.txt")
    _git(repo, "commit", "-m", "Task work")
    _git(repo, "push", "origin", "parked")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(stack, "shell", lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10))
    return repo, _git(repo, "rev-parse", "dev")


def test_the_stacked_base_of_another_repository_is_the_task_fork_from_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    _git(tmp_path, "init", "-b", "eng-a", str(other))
    _git(other, "-c", "user.email=t@example.invalid", "-c", "user.name=T", "commit", "--allow-empty", "-m", "Other")
    repo, fork = _task_repo(tmp_path, monkeypatch)
    dep = {"id": "a", "branch": "eng-a", "branch_repo": str(other)}
    assert stack._foreign([dep]) == [dep]
    assert stack._stacked_base([dep], [dep]) == fork
    missing = ["git", "-C", str(repo), "cat-file", "-e", _git(other, "rev-parse", "eng-a")]
    assert subprocess.run(missing, capture_output=True, check=False).returncode != 0


def test_restack_of_a_task_parked_on_another_repository_rebases_onto_dev(parked, tmp_path, monkeypatch, capsys):
    ledger = parked[1]
    repo, fork = _task_repo(tmp_path, monkeypatch)
    _git(repo, "switch", "dev")
    (repo / "dev.txt").write_text("integration\n")
    _git(repo, "add", "dev.txt")
    _git(repo, "commit", "-m", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "-c", "finisher", "parked")
    gone = str(tmp_path / "gone.git")
    ledger.rows["a"].update({"state": "done", "branch_repo": gone})
    ledger.rows["t1"].update({"branch": "parked", "stacked_base": fork, "parked_on": ["a"], "parked_repos": [gone]})
    assert restack() == 0
    assert _git(repo, "log", "--format=%s", "origin/dev..HEAD") == "Task work"
    assert _git(repo, "rev-parse", "HEAD^") == _git(repo, "rev-parse", "origin/dev")
    assert (repo / "dev.txt").read_text() == "integration\n" and (repo / "task.txt").read_text() == "task work\n"
    assert ledger.rows["t1"]["parked_on"] == []
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"task": "t1", "parked_on": []}


def test_restack_fetches_origin_over_https_when_its_ssh_host_cannot_be_verified(stacked_repo, monkeypatch):
    _, ledger, repo, _ = stacked_repo
    calls = []
    real = stack.shell
    whole = "+refs/heads/*:refs/remotes/origin/*"

    def answer(argv):
        calls.append(argv)
        if argv == ["git", "fetch", "origin"]:
            return subprocess.CompletedProcess(argv, 128, stdout="", stderr=UNVERIFIED)
        if argv == ["git", "remote", "get-url", "origin"]:
            return subprocess.CompletedProcess(argv, 0, stdout="git@github.com:O/r.git\n", stderr="")
        if argv == [*PROMPTLESS, "git", "fetch", "--", "https://github.com/O/r.git", whole]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        return real(argv)

    monkeypatch.setattr(stack, "shell", answer)
    assert restack() == 0
    assert [*PROMPTLESS, "git", "fetch", "--", "https://github.com/O/r.git", whole] in calls
    assert ledger.rows["t1"]["parked_on"] == []


def test_restack_reports_only_conflicted_files_when_other_work_changes(stacked_repo, monkeypatch, capsys):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "switch", "dev")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    real_shell = stack.shell

    def concurrent_change(argv):
        done = real_shell(argv)
        if argv[1] == "rebase" and done.returncode != 0:
            (repo / "blocker.txt").write_text("unrelated work\n")
        return done

    monkeypatch.setattr(stack, "shell", concurrent_change)
    capsys.readouterr()
    assert restack() == 1
    err = capsys.readouterr().err
    assert err.partition("\nConflicted files:\n")[2].partition("\nResolve")[0] == "shared.txt"
    assert "blocker.txt" in _git(repo, "diff", "--name-only", "--diff-filter=u")
    assert (repo / "blocker.txt").read_text() == "unrelated work\n"
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.updates == []


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"parked_on": []}, "no parked work"),
        ({"stacked_base": ""}, "no parked work"),
        ({"parked_on": ["missing"]}, "unfinished parked dependency"),
        ({"parked_on": ["a", "missing"]}, "unfinished parked dependency"),
    ],
)
def test_restack_refuses_invalid_task_metadata(stacked_repo, capsys, fields, message):
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"].update(fields)
    before = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    assert restack() == 1
    assert message in capsys.readouterr().err
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.updates == []


def test_restack_waits_for_every_blocker(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    ledger.rows["a"]["state"] = "pr"
    capsys.readouterr()
    assert restack() == 1
    assert "unfinished parked dependency" in capsys.readouterr().err
    assert ledger.updates == []


@pytest.mark.parametrize("branch", ["dev", "main", "master", "v1"])
def test_restack_refuses_protected_branches(stacked_repo, capsys, branch):
    _, ledger, repo, _ = stacked_repo
    if branch == "dev":
        _git(repo, "switch", branch)
    else:
        _git(repo, "switch", "-c", branch)
    before = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err.startswith("swarm: restack needs a task worktree branch")
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.updates == []


@pytest.mark.parametrize("tracked", [True, False])
def test_restack_refuses_uncommitted_work(stacked_repo, capsys, tracked):
    _, ledger, repo, _ = stacked_repo
    file = repo / ("shared.txt" if tracked else "new.txt")
    file.write_text("keep my work\n")
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err == "swarm: restack needs a clean worktree\n"
    assert file.read_text() == "keep my work\n"
    assert ledger.updates == []


def test_restack_refuses_detached_head(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "switch", "--detach")
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err.startswith("swarm: restack needs a task worktree branch")
    assert ledger.updates == []


def test_restack_refuses_a_base_outside_task_history(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    ledger.rows["t1"]["stacked_base"] = _git(repo, "rev-parse", "origin/dev")
    capsys.readouterr()
    assert restack() == 1
    assert "stacked base is not in this branch" in capsys.readouterr().err
    assert ledger.updates == []


def test_restack_refuses_a_branch_without_parked_task_work(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "fetch", "origin")
    _git(repo, "switch", "-c", "unrelated", "origin/dev")
    (repo / "other.txt").write_text("other work\n")
    _git(repo, "add", "other.txt")
    _git(repo, "commit", "-m", "Other work")
    before = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()
    assert restack() == 1
    assert "parked branch" in capsys.readouterr().err
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.updates == []


def test_restack_can_finish_after_the_engineer_resolves_a_conflict(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "switch", "dev")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    assert restack() == 1
    (repo / "shared.txt").write_text("resolved task work\n")
    _git(repo, "add", "shared.txt")
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    before = _git(repo, "rev-parse", "HEAD")
    assert restack() == 0
    assert _git(repo, "rev-parse", "HEAD") == before
    assert _git(repo, "log", "--format=%s", "origin/dev..HEAD") == "Task work"
    assert ledger.rows["t1"]["parked_on"] == []


@pytest.mark.parametrize("keep_history", [True, False])
def test_restack_recovers_a_conflict_when_dev_keeps_the_stacked_base(stacked_repo, keep_history):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "switch", "dev")
    _git(repo, "merge", "--no-edit", "blocker")
    (repo / "shared.txt").write_text("integration work\n")
    _git(repo, "commit", "-am", "Integration work")
    _git(repo, "push", "origin", "dev")
    _git(repo, "switch", "finisher")
    assert restack() == 1
    if keep_history:
        (repo / "shared.txt").write_text("resolved task work\n")
        _git(repo, "add", "shared.txt")
        _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    else:
        _git(repo, "rebase", "--skip")
    assert restack() == 0
    assert ledger.rows["t1"]["parked_on"] == []
    assert _git(repo, "merge-base", "origin/dev", "HEAD") == _git(repo, "rev-parse", "origin/dev")
    assert not (repo / _git(repo, "rev-parse", "--git-path", "agentihooks-restack.json")).exists()


def test_restack_fetch_failure_preserves_parked_work(stacked_repo, capsys):
    _, ledger, repo, _ = stacked_repo
    _git(repo, "remote", "set-url", "origin", str(repo / "missing"))
    capsys.readouterr()
    assert restack() == 1
    assert "cannot fetch origin" in capsys.readouterr().err
    assert ledger.updates == []


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["git", "symbolic-ref"], "restack needs a task worktree branch"),
        (["git", "status"], "cannot inspect the worktree"),
        (["git", "fetch"], "cannot fetch origin"),
        (["git", "rev-parse", "--verify"], "cannot resolve the stacked base"),
        (["git", "rev-parse", "--git-path"], "cannot locate restack state"),
        (["git", "rev-parse", "origin/dev"], "cannot resolve origin/dev"),
    ],
)
def test_restack_reports_failed_git_commands(stacked_repo, monkeypatch, capsys, command, message):
    _, ledger, repo, _ = stacked_repo
    real_shell = stack.shell

    def failed(argv):
        if argv[: len(command)] == command:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="git failure\n")
        return real_shell(argv)

    monkeypatch.setattr(stack, "shell", failed)
    capsys.readouterr()
    before = _git(repo, "rev-parse", "HEAD")
    assert restack() == 1
    assert capsys.readouterr().err == f"swarm: {message}: git failure\n"
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.updates == []


def test_restack_reports_failure_to_list_conflicts(stacked_repo, monkeypatch, capsys):
    _, ledger, _, _ = stacked_repo
    real_shell = stack.shell

    def failed(argv):
        if argv[1] in ("rebase", "diff"):
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="git failure\n")
        return real_shell(argv)

    monkeypatch.setattr(stack, "shell", failed)
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err == "swarm: cannot list conflicted files: git failure\n"
    assert ledger.updates == []


@pytest.mark.parametrize("valid_context", [True, False])
def test_restack_refuses_a_checkpoint_without_both_identity_and_target_history(stacked_repo, capsys, valid_context):
    _, ledger, repo, base = stacked_repo
    _git(repo, "fetch", "origin")
    _git(repo, "switch", "-c", "unrelated", "origin/dev")
    path = repo / _git(repo, "rev-parse", "--git-path", "agentihooks-restack.json")
    context = ["sw", "t1", "unrelated", base] if valid_context else ["wrong"]
    onto = base if valid_context else _git(repo, "rev-parse", "origin/dev")
    path.write_text(json.dumps({"context": context, "onto": onto}))
    capsys.readouterr()
    before = _git(repo, "rev-parse", "HEAD")
    assert restack() == 1
    assert capsys.readouterr().err == (
        "swarm: the stacked base is not in this branch; use a worktree cut from the parked branch\n"
    )
    assert _git(repo, "rev-parse", "HEAD") == before
    assert ledger.rows["t1"]["parked_on"] == ["a"]
    assert ledger.updates == []


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"parked_on": []}, "this task has no parked work with a stacked base"),
        ({"stacked_base": ""}, "this task has no parked work with a stacked base"),
        ({"parked_on": ["missing"]}, "this task still has an unfinished parked dependency"),
    ],
)
def test_restack_metadata_refusals_name_the_missing_requirement(stacked_repo, capsys, fields, message):
    _, ledger, _, _ = stacked_repo
    ledger.rows["t1"].update(fields)
    capsys.readouterr()
    assert restack() == 1
    assert capsys.readouterr().err == f"swarm: {message}\n"
    assert ledger.updates == []
