import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, landing, merge_queue, publish, run_wait
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from tests.swarm.expert_fixture import EXPERT, SECOND_EXPERT, started, store

pytestmark = pytest.mark.unit
_fixtures = (store,)

GATE = """import argparse, json, subprocess, sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--landing", action="store_true")
landing = parser.parse_args().landing


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


folder = Path(git("rev-parse", "--absolute-git-dir"))
head = git("rev-parse", "HEAD")
with (folder / "checks").open("a") as out:
    out.write(json.dumps({"head": head, "landing": landing}) + "\\n")
if Path("red.txt").exists():
    print("ci_prepush: size limits failed")
    sys.exit(1)
if Path("warn.txt").exists():
    print("ci_prepush: deleted skills\\n::warning::a profile lists the skill")
if not (folder / "unstamped").exists():
    (folder / "ci_prepush").write_text(head)
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(root: Path, name: str, text: str) -> str:
    (root / name).write_text(text)
    git(root, "add", name)
    git(root, "commit", "-qm", f"write {name}")
    return git(root, "rev-parse", "HEAD")


class Bench(SimpleNamespace):
    root: Path
    other: Path
    remote: Path

    def checks(self) -> list[dict[str, Any]]:
        path = Path(git(self.root, "rev-parse", "--absolute-git-dir"), "checks")
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def dev(self) -> str:
        return git(self.remote, "rev-parse", "dev")

    def move(self, name: str, text: str = "theirs\n") -> str:
        git(self.other, "pull", "-q", "--rebase", "origin", "dev")
        head = commit(self.other, name, text)
        git(self.other, "push", "-q", "origin", "HEAD:dev")
        return head

    def moving(self, times: int) -> Callable[[Path, str], None]:
        left = iter(range(times))

        def guard(root: Path, slug: str) -> None:
            if (index := next(left, None)) is not None:
                self.move(f"theirs{index}.txt")

        return guard

    def land(self, guard: Callable[[Path, str], None] | None = None, attempts: int = 5) -> dict[str, Any]:
        return landing.onto_dev(self.root, sys.executable, "sw", attempts, guard or (lambda root, slug: None))


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    config = tmp_path / "gitconfig"
    config.write_text("[user]\nname = t\nemail = t@example.com\n[core]\nhooksPath = /dev/null\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM_TASK", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    remote, first = tmp_path / "remote.git", tmp_path / "first"
    git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(first))
    git(first, "checkout", "-q", "-B", "dev")
    gate = first / "scripts" / "ci_prepush"
    gate.mkdir(parents=True)
    (first / "scripts" / "__init__.py").write_text("")
    (gate / "__init__.py").write_text("")
    (gate / "__main__.py").write_text(GATE)
    (first / "shared.txt").write_text("base\n")
    git(first, "add", "scripts", "shared.txt")
    git(first, "commit", "-qm", "base")
    git(first, "push", "-q", "origin", "dev", "dev:main")
    other, root = tmp_path / "other", tmp_path / "work"
    git(tmp_path, "clone", "-q", "-b", "dev", str(remote), str(other))
    git(first, "worktree", "add", "-q", "-b", "engineer-test", str(root), "origin/dev")
    commit(root, "mine.txt", "mine\n")
    return Bench(root=root, other=other, remote=remote)


@pytest.mark.feature("one-landing-step")
def test_a_push_refused_because_dev_moved_is_rebased_checked_again_and_landed(bench: Bench) -> None:
    landed = bench.land(bench.moving(2))

    head = git(bench.root, "rev-parse", "HEAD")
    assert bench.dev() == head == landed["head"]
    assert git(bench.remote, "log", "--format=%s", "dev").splitlines() == [
        "write mine.txt",
        "write theirs1.txt",
        "write theirs0.txt",
        "base",
    ]
    checks = bench.checks()
    assert [row["attempt"] for row in landed["attempts"]] == [1, 2, 3]
    assert [row["landing"] for row in checks] == [True] * 3
    assert len({row["head"] for row in checks}) == 3 and checks[-1]["head"] == head


@pytest.mark.feature("one-landing-step")
def test_a_quiet_dev_takes_one_attempt_and_names_the_commit(bench: Bench) -> None:
    landed = bench.land()

    assert landed["commit"] == f"{bench.remote}/commit/{bench.dev()}"
    assert [set(row) for row in landed["attempts"]] == [{"attempt", "fetch", "rebase", "check", "push"}]


@pytest.mark.feature("prepush-deleted-skills")
def test_a_landing_shows_the_warnings_of_its_green_check(bench: Bench, capsys: pytest.CaptureFixture[str]) -> None:
    commit(bench.root, "warn.txt", "x\n")

    bench.land()

    assert bench.dev() == git(bench.root, "rev-parse", "HEAD")
    shown = [line for line in capsys.readouterr().err.splitlines() if not line.startswith("land: ")]
    assert shown == ["::warning::a profile lists the skill"]


@pytest.mark.feature("one-landing-step")
def test_a_head_already_checked_on_an_unmoved_dev_is_pushed_without_another_check(bench: Bench) -> None:
    subprocess.run([sys.executable, "-m", "scripts.ci_prepush"], cwd=bench.root, check=True)

    bench.land()

    assert len(bench.checks()) == 1
    assert bench.dev() == git(bench.root, "rev-parse", "HEAD")


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_a_head_whose_pass_is_none_for_a_landing_is_checked_again_before_it_lands(bench: Bench) -> None:
    subprocess.run([sys.executable, "-m", "scripts.ci_prepush"], cwd=bench.root, check=True)
    folder = Path(git(bench.root, "rev-parse", "--absolute-git-dir"))
    (folder / "ci_prepush.owed").write_text(git(bench.root, "rev-parse", "HEAD"))

    bench.land()

    assert [row["landing"] for row in bench.checks()] == [False, True]


@pytest.mark.feature("one-landing-step")
def test_the_attempts_are_bounded_and_nothing_lands_when_dev_never_rests(bench: Bench) -> None:
    with pytest.raises(SwarmError, match="dev moved during each of 3 attempts, so nothing landed"):
        bench.land(bench.moving(9), attempts=3)

    assert len(bench.checks()) == 3
    assert "write mine.txt" not in git(bench.remote, "log", "--format=%s", "dev")


@pytest.mark.feature("one-landing-step")
def test_a_conflict_stops_the_landing_with_the_file_and_leaves_the_worktree_as_it_was(bench: Bench) -> None:
    mine = commit(bench.root, "shared.txt", "mine\n")
    theirs = bench.move("shared.txt")

    with pytest.raises(SwarmError, match="the rebase on dev conflicts in shared.txt"):
        bench.land()

    assert git(bench.root, "rev-parse", "HEAD") == mine
    assert git(bench.root, "status", "--porcelain") == ""
    assert (bench.dev(), bench.checks()) == (theirs, [])


@pytest.mark.feature("one-landing-step")
def test_a_red_check_stops_the_landing_with_its_reason(bench: Bench) -> None:
    commit(bench.root, "red.txt", "red\n")
    dev = bench.dev()

    with pytest.raises(SwarmError, match="(?s)the prepush check is red.*size limits failed"):
        bench.land()

    assert bench.dev() == dev


NAMED = "mine.txt:1: planted-rule: Say why."
PROOF = "https://github.com/team/repo/actions/runs/5"


def _proven(bench: Bench, monkeypatch: pytest.MonkeyPatch, answer: Exception | None = None) -> None:
    """Have GitHub hold one type proof of the head as it stands, whose rule scan names a line of mine.txt."""
    graded, tree = git(bench.root, "rev-parse", "HEAD", "HEAD^{tree}").split()
    suite = {
        "branch": {"name": "engineer-test"},
        "commit": {"tree": {"oid": tree}},
        "checkRuns": {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]},
    }

    suite["landingChecks"] = suite["checkRuns"]

    def graphql(query: str, variables: dict[str, str], timeout: float) -> dict[str, Any]:
        return {"resource": {"runs": {"nodes": [{"url": PROOF, "checkSuite": suite}]}}}

    def findings(target: str, caller: str) -> tuple[str, list[tuple[str, str]]]:
        assert target == PROOF
        if answer:
            raise answer
        return graded, [("mine.txt", NAMED)]

    monkeypatch.setattr(landing.publish_queue, "github", lambda remote: ("team", "repo"))
    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(run_wait, "static_findings", findings)


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_finding_of_the_type_proof_stops_the_landing_also_after_a_rebase(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _proven(bench, monkeypatch)
    theirs = bench.move("theirs.txt")

    with pytest.raises(SwarmError, match=f"(?s)type proof {PROOF} holds this landing.*{NAMED}"):
        bench.land()

    assert bench.dev() == theirs


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_finding_whose_file_changed_since_the_proof_stops_no_landing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _proven(bench, monkeypatch)
    repaired = commit(bench.root, "mine.txt", "repaired\n")

    assert bench.land()["head"] == repaired


@pytest.mark.feature("type-proof-names-static-findings")
def test_a_proof_github_does_not_answer_for_stops_no_landing(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    _proven(bench, monkeypatch, run_wait.Unreachable("HTTP 502"))

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("one-landing-step")
def test_a_check_that_turns_red_on_a_retry_stops_the_landing(bench: Bench) -> None:
    def guard(root: Path, slug: str) -> None:
        bench.move("red.txt")

    with pytest.raises(SwarmError, match="the prepush check is red"):
        bench.land(guard)

    assert "write mine.txt" not in git(bench.remote, "log", "--format=%s", "dev")


@pytest.mark.feature("one-landing-step")
def test_a_check_that_leaves_no_evidence_pushes_nothing(bench: Bench) -> None:
    dev = bench.dev()
    Path(git(bench.root, "rev-parse", "--absolute-git-dir"), "unstamped").touch()

    with pytest.raises(SwarmError, match="no passing prepush evidence"):
        bench.land()

    assert bench.dev() == dev


@pytest.mark.feature("one-landing-step")
def test_a_push_refused_while_dev_stands_still_is_not_tried_again(bench: Bench) -> None:
    hook = bench.remote / "hooks" / "update"
    hook.write_text("#!/bin/sh\necho 'dev is locked' >&2\nexit 1\n")
    hook.chmod(0o755)
    git(bench.remote, "config", "core.hooksPath", str(hook.parent))

    with pytest.raises(SwarmError, match="(?s)dev did not move.*dev is locked"):
        bench.land()

    assert len(bench.checks()) == 1


@pytest.mark.feature("one-landing-step")
def test_uncommitted_changes_and_an_empty_landing_are_refused(bench: Bench) -> None:
    (bench.root / "mine.txt").write_text("dirty\n")
    with pytest.raises(SwarmError, match="set aside the tracked changes"):
        bench.land()
    git(bench.root, "checkout", "-q", "mine.txt")
    bench.land()

    with pytest.raises(SwarmError, match="nothing to land"):
        bench.land()


@pytest.mark.feature("one-landing-step")
def test_a_fetch_that_loses_the_shared_ref_to_a_parallel_one_runs_again(bench: Bench, tmp_path: Path) -> None:
    hooks, seen = tmp_path / "hooks", tmp_path / "seen"
    hooks.mkdir()
    hook = hooks / "reference-transaction"
    hook.write_text(
        f'#!/bin/sh\n[ "$1" = prepared ] || exit 0\ngrep -q refs/remotes/origin/dev || exit 0\n'
        f"[ -e '{seen}' ] && exit 0\ntouch '{seen}'\nexit 1\n"
    )
    hook.chmod(0o755)
    git(bench.root, "config", "core.hooksPath", str(hooks))
    bench.move("theirs.txt")

    bench.land()

    assert seen.exists()
    assert bench.dev() == git(bench.root, "rev-parse", "HEAD")


@pytest.mark.feature("one-landing-step")
def test_every_attempt_is_judged_by_the_guards_of_a_typed_push(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager
    from hooks.context import blocker_window, prepush_guard

    seen: list[tuple[str, str]] = []
    judged = prepush_guard.check_prepush
    move = bench.moving(1)

    def check(payload: dict[str, Any]) -> None:
        seen.append((payload["tool_input"]["command"], git(bench.root, "rev-parse", "HEAD")))
        judged(payload)
        move(bench.root, "sw")

    monkeypatch.setattr(prepush_guard, "check_prepush", check)
    monkeypatch.setattr(blocker_window, "held_push", lambda root, branch, slug: None)
    monkeypatch.setattr(blocker_window, "checked", lambda payload: None)

    bench.land(landing.judge)

    assert [command for command, _ in seen] == [f"cd {bench.root} && git push origin HEAD:dev"] * 2
    assert [head for _, head in seen] == [row["head"] for row in bench.checks()]
    dev = commit(bench.root, "more.txt", "more\n")
    monkeypatch.setattr(blocker_window, "held_push", lambda root, branch, slug: f"{slug} holds {branch}")
    with pytest.raises(SwarmError, match="sw holds dev"):
        bench.land(landing.judge)
    monkeypatch.setattr(blocker_window, "held_push", lambda root, branch, slug: None)

    def refuse(payload: dict[str, Any]) -> None:
        raise hook_manager.BlockAction("BLOCKED: a guard said no")

    monkeypatch.setattr(landing, "_check_shell_guards", refuse)
    with pytest.raises(SwarmError, match="a guard said no"):
        bench.land(landing.judge)
    assert bench.dev() != dev


@pytest.mark.feature("one-landing-step")
def test_a_push_that_reached_dev_before_its_answer_was_lost_counts_as_landed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = landing.git_https.run

    def lost(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        done = run(argv, **options)
        return subprocess.CompletedProcess(argv, 1, "", "connection lost") if argv[1] == "push" else done

    monkeypatch.setattr(landing.git_https, "run", lost)

    assert bench.land()["head"] == bench.dev()
    assert len(bench.checks()) == 1


@pytest.mark.feature("one-landing-step")
def test_a_commit_made_after_the_check_is_not_pushed_with_it(bench: Bench) -> None:
    landed = bench.land(lambda root, slug: None if commit(root, "late.txt", "late\n") else None)

    assert landed["head"] == bench.checks()[0]["head"] == bench.dev()
    assert "write late.txt" not in git(bench.remote, "log", "--format=%s", "dev")


@pytest.mark.feature("one-landing-step")
def test_every_push_is_unforced_and_names_only_dev(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    run, pushes = landing.git_https.run, list[list[str]]()

    def seen(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if argv[1] == "push":
            pushes.append(argv)
        return run(argv, **options)

    monkeypatch.setattr(landing.git_https, "run", seen)
    bench.land(bench.moving(1))

    assert pushes == [["git", "push", "origin", f"{row['head']}:dev"] for row in bench.checks()]
    assert len(pushes) == 2


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize("lost", [False, True])
def test_the_command_lands_the_worktree_of_the_agents_task_while_the_agent_holds_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    held = {"id": "t1", "claimed_by": "engineer@test", "state": "claimed", "branch": "engineer-test"}
    answers = iter([held, {**held, "claimed_by": "engineer@next"} if lost else held])
    ledger: Any = SimpleNamespace(task=lambda slug, task_id: next(answers))
    monkeypatch.setattr(publish, "gate_python", lambda primary: sys.executable)
    monkeypatch.setattr(landing, "judge", lambda root, slug: None)
    monkeypatch.chdir(bench.root)
    dev, agent, repo = bench.dev(), AgentRecord("engineer@test", "eng", "t1"), str(bench.root.parent / "first")

    if lost:
        with pytest.raises(SwarmError, match="requires this agent's claimed task"):
            landing.land("sw", agent, repo, ledger)
        assert bench.dev() == dev
    else:
        assert landing.land("sw", agent, repo, ledger)["head"] == bench.dev() != dev


@pytest.mark.feature("landing-current-branch-proof")
def test_a_refused_landing_preserves_the_tasks_owned_branch(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    held = {"id": "t1", "claimed_by": "engineer@test", "state": "claimed", "branch": "engineer-test"}
    saved = dict(held)
    ledger: Any = SimpleNamespace(task=lambda slug, task_id: dict(held))
    monkeypatch.setattr(publish, "gate_python", lambda primary: sys.executable)
    monkeypatch.setattr(landing, "_check", lambda *args: (_ for _ in ()).throw(SwarmError("proof is red")))
    monkeypatch.chdir(bench.root)
    before = bench.dev()

    with pytest.raises(SwarmError, match="proof is red"):
        landing.land("sw", AgentRecord("engineer@test", "eng", "t1"), str(bench.root.parent / "first"), ledger)

    assert held == saved
    assert bench.dev() == before


@pytest.mark.feature("landing-current-branch-proof")
@pytest.mark.parametrize("recorded", ["", "engineer-test"])
@pytest.mark.parametrize("base", ["dev", "main", "master", "v1"])
def test_a_checkout_on_a_base_branch_never_records_it_as_the_task_branch(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, base: str, recorded: str
) -> None:
    first = bench.root.parent / "first"
    git(first, "push", "-q", "origin", f"HEAD:refs/heads/{base}")
    git(first, "checkout", "-q", "-B", base)
    row = {"id": "t1", "branch": recorded, "repository_branches": {str(first): recorded}}
    ledger = SimpleNamespace(task=lambda slug, task_id: row, update_task=lambda *args, **kwargs: row.update(args[2]))
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    monkeypatch.setattr(cli, "_worker", lambda store, args: AgentRecord("engineer@test", "eng", "t1"))
    monkeypatch.chdir(first)
    store_stub: Any = SimpleNamespace(config=lambda slug: SimpleNamespace(repo=str(first)))

    with pytest.raises(SwarmError) as refused:
        cli.cmd_branch(store_stub, argparse.Namespace(slug="sw"))

    assert str(refused.value) == f"swarm branch runs in the task worktree; this checkout is on the base branch {base}"
    assert publish.repository_task(first, row)["branch"] == row["branch"] == recorded


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize("lost", [False, True])
def test_an_expert_lands_its_own_worktree_with_no_task_while_it_holds_its_seat(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    answers = iter([False, lost])

    def seated() -> None:
        if next(answers):
            raise SwarmError("the seat is lost")

    ledger: Any = SimpleNamespace()
    git(bench.root, "branch", "-m", "expert-test")
    monkeypatch.setattr(publish, "gate_python", lambda primary: sys.executable)
    monkeypatch.setattr(landing, "judge", lambda root, slug: None)
    monkeypatch.chdir(bench.root)
    dev, agent, repo = bench.dev(), AgentRecord("expert@test", "expert", "expert-1"), str(bench.root.parent / "first")

    if lost:
        with pytest.raises(SwarmError, match="the seat is lost"):
            landing.land("sw", agent, repo, ledger, seated)
        assert bench.dev() == dev
    else:
        assert landing.land("sw", agent, repo, ledger, seated)["head"] == bench.dev() != dev
    assert len(bench.checks()) == 1


@pytest.mark.feature("one-landing-step")
def test_an_expert_lands_no_worktree_of_another_agent(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger: Any = SimpleNamespace()
    dev, agent, repo = bench.dev(), AgentRecord("expert@test", "expert", "expert-1"), str(bench.root.parent / "first")

    monkeypatch.chdir(bench.root)
    with pytest.raises(SwarmError, match="does not belong"):
        landing.land("sw", agent, repo, ledger, lambda: None)
    monkeypatch.chdir(bench.root.parent / "first")
    with pytest.raises(SwarmError, match="run land in your own worktree"):
        landing.land("sw", agent, repo, ledger, lambda: None)

    assert (bench.dev(), bench.checks()) == (dev, [])


@pytest.fixture
def left(bench: Bench, store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The worktree expert 1 left when expert 2 took its seat, with expert 3 on another lineage; the trees judged."""
    judged: list[Path] = []
    first, other = started(store).seat, started(store).seat
    for at, (seat, name) in enumerate([(first, EXPERT), (first, SECOND_EXPERT), (other, "expert@a1b2c3-0003")]):
        store.seats.occupy(seat, name, at)
    git(bench.root, "branch", "-m", "expert-a1b2c3-0001")
    monkeypatch.setattr(publish, "gate_python", lambda primary: sys.executable)
    monkeypatch.setattr(landing, "judge", lambda root, slug: judged.append(root))
    monkeypatch.chdir(bench.root)
    return judged


def landed_by(bench: Bench, store: RedisStore, monkeypatch: pytest.MonkeyPatch, agent: AgentRecord) -> None:
    store.put_agent("sw", agent)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent.name)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    landing.command(store, "sw", agent, lambda: agent, str(bench.root.parent / "first"))


SUCCESSOR = AgentRecord(SECOND_EXPERT, "expert", "expert-1", seat="expert-1@sw")


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize("branch", ["expert-a1b2c3-0001", "expert-a1b2c3-0001-2"])
def test_an_expert_lands_the_worktree_an_earlier_expert_of_its_lineage_left(
    bench: Bench,
    store: RedisStore,
    left: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    branch: str,
) -> None:
    git(bench.root, "branch", "-m", branch)
    dev = bench.dev()

    landed_by(bench, store, monkeypatch, SUCCESSOR)

    assert json.loads(capsys.readouterr().out)["head"] == bench.dev() != dev
    assert (len(bench.checks()), left) == (1, [bench.root])


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize(
    ("branch", "folder", "refusal"),
    [
        ("expert-a1b2c3-00010", "work", "does not belong to this task"),
        ("my-expert-a1b2c3-0001", "work", "does not belong to this task"),
        ("expert-a1b2c3-0001", "first", "run land in your own worktree"),
    ],
)
def test_an_expert_lands_an_earlier_worktree_only_by_its_exact_name_and_from_inside_it(
    bench: Bench,
    store: RedisStore,
    left: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    branch: str,
    folder: str,
    refusal: str,
) -> None:
    git(bench.root, "branch", "-m", branch)
    monkeypatch.chdir(bench.root.parent / folder)
    dev = bench.dev()

    with pytest.raises(SwarmError, match=refusal):
        landed_by(bench, store, monkeypatch, SUCCESSOR)

    assert (bench.dev(), bench.checks(), left) == (dev, [], [])


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize(
    "agent",
    [
        AgentRecord("expert@a1b2c3-0003", "expert", "expert-2", seat="expert-2@sw"),
        AgentRecord("engineer@a1b2c3-0002", "eng", "t1", seat="eng-1@sw"),
    ],
)
def test_a_worktree_an_expert_left_is_refused_to_every_agent_outside_its_lineage(
    bench: Bench, store: RedisStore, left: list[Path], monkeypatch: pytest.MonkeyPatch, agent: AgentRecord
) -> None:
    held = {"id": "t1", "claimed_by": agent.name, "state": "claimed"}
    monkeypatch.setattr(landing, "LedgerClient", lambda: SimpleNamespace(task=lambda slug, task_id: held))
    dev = bench.dev()

    with pytest.raises(SwarmError, match="does not belong to this task"):
        landed_by(bench, store, monkeypatch, agent)

    assert (bench.dev(), bench.checks(), left) == (dev, [], [])


@pytest.mark.feature("lab-lint-rule-landing")
def test_changed_lint_is_checked_after_rebase_before_any_landing_push(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_lab import lint_landing

    before = bench.dev()
    moved = bench.move("new-base.txt")
    seen: list[str] = []

    def refuse(root: Path, slug: str) -> None:
        assert git(root, "merge-base", "HEAD", "origin/dev") == moved
        assert bench.dev() == moved
        seen.append(git(root, "rev-parse", "HEAD"))
        raise SwarmError("protected lint refuses changed rule; land the rule, release, then data")

    monkeypatch.setattr(lint_landing, "check", refuse)
    with pytest.raises(SwarmError, match="protected lint"):
        bench.land()
    assert before != moved == bench.dev()
    assert seen == [git(bench.root, "rev-parse", "HEAD")]


@pytest.mark.feature("landing-grade-service-address")
@pytest.mark.parametrize("conclusion", ["SUCCESS", "FAILURE", "IN_PROGRESS", "missing"])
def test_an_unknown_lab_grade_lands_only_with_a_green_github_proof_of_the_current_tree(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], conclusion: str
) -> None:
    _proven(bench, monkeypatch)
    head = git(bench.root, "rev-parse", "HEAD")
    tree = git(bench.root, "rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(run_wait, "static_findings", lambda target, caller: (head, []))
    suite = {
        "branch": {"name": "engineer-test"},
        "commit": {"tree": {"oid": tree}},
        "checkRuns": {
            "nodes": [
                {"status": "IN_PROGRESS" if conclusion == "IN_PROGRESS" else "COMPLETED", "conclusion": conclusion}
            ]
        },
    }
    suite["landingChecks"] = suite["checkRuns"]
    runs = [] if conclusion == "missing" else [{"url": PROOF, "checkSuite": suite}]
    monkeypatch.setattr(merge_queue, "graphql", lambda *args, **kwargs: {"resource": {"runs": {"nodes": runs}}})
    unknown = f"lab grade unknown at http://scheduler:9108/grades/{head}: connection refused"
    monkeypatch.setattr(landing.lint_landing, "check", lambda root, slug: unknown)
    before = bench.dev()
    if conclusion == "SUCCESS":
        assert bench.land()["head"] == bench.dev() == head
        assert unknown in capsys.readouterr().err
    else:
        with pytest.raises(SwarmError, match="grade unknown"):
            bench.land()
        assert bench.dev() == before


@pytest.mark.feature("landing-grade-service-address")
def test_an_unknown_grade_cannot_reuse_a_green_proof_from_before_the_rebase(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _proven(bench, monkeypatch)
    head = git(bench.root, "rev-parse", "HEAD")
    monkeypatch.setattr(run_wait, "static_findings", lambda target, caller: (head, []))
    before = bench.move("new-base.txt")
    monkeypatch.setattr(landing.lint_landing, "check", lambda root, slug: "lab grade unknown at http://scheduler:9108")
    with pytest.raises(SwarmError, match="grade unknown"):
        bench.land()
    assert bench.dev() == before
