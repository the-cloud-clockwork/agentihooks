import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.handoff.envelope import build as envelope
from scripts.swarm import prompt
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import STARTUP_GRACE_MS, tick
from tests.test_worktree_skill import WtBase

PREDECESSOR = "engineer@a1b2c3-0001"
SUCCESSOR = "engineer@a1b2c3-0002"
CONTINUED = {
    "branch": "engineer-a1b2c3-0001",
    "remote_branch": "engineer-a1b2c3-0001",
    "remote_head": "4f2a9c0",
    "continue_from": "origin/engineer-a1b2c3-0001",
    "fresh_reason": "none",
}
FRESH = {**CONTINUED, "remote_head": "none", "continue_from": "fresh"}
FRESH["fresh_reason"] = "branch engineer-a1b2c3-0001 is not on the remote"


def _task(envelope=None):
    task = {"id": "t1", "title": "task", "description": "task", "seat": "eng-1@sw", "handoff": "document"}
    return {**task, "handoff_envelope": envelope} if envelope else task


def _prepare(case: WtBase, name: str, task: dict[str, Any]) -> str:
    from unittest.mock import patch

    from scripts.swarm import publish
    from tests.swarm.test_tick import FakeLedger

    ledger = FakeLedger([{**task, "claimed_by": name, "state": "claimed"}])
    original = publish.execute

    def execute(argv: list[str], root: Path, env: dict[str, str] | None = None) -> str:
        if argv[0] == "bash":
            cut = case.run_wt(argv[2], name.replace("@", "-"), *argv[3:])
            case.assertEqual(cut.returncode, 0, cut.stderr)
            return cut.stdout
        return original(argv, root, env={**(env or {}), **case.env})

    with patch.object(publish, "execute", side_effect=execute), patch.object(publish, "existing", return_value=None):
        return str(publish.prepare("sw", AgentRecord(name, "eng", task["id"]), str(case.primary), ledger)["worktree"])


@pytest.mark.feature("continued-code-prompt-uses-prepare")
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_successor_prepares_its_worktree_without_forcing_the_predecessors_branch(kind: str) -> None:
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, {**_task(CONTINUED), "kind": kind})
    assert "2. Prepare your task worktree: agentihooks swarm sw prepare " in rendered
    assert "wt.sh new engineer-a1b2c3-0002 --from origin/engineer-a1b2c3-0001" not in rendered
    assert "git push -u origin HEAD:engineer-a1b2c3-0001" not in rendered


def test_a_successor_whose_branch_is_gone_starts_fresh_and_reads_why():
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, _task(FRESH))
    assert "branch engineer-a1b2c3-0001 is not on the remote" in rendered
    assert "--from" not in rendered
    assert "wt.sh new engineer-a1b2c3-0002 (" in rendered


@pytest.mark.parametrize("kind", ["troubleshoot", "tune", "ops"])
def test_every_kind_that_cuts_a_worktree_continues_the_branch(kind):
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, {**_task(CONTINUED), "kind": kind})
    assert "wt.sh new engineer-a1b2c3-0002 --from origin/engineer-a1b2c3-0001" in rendered


def test_a_first_life_has_no_branch_to_continue():
    assert "--from" not in prompt.build("sw", "/repo", "eng", SUCCESSOR, _task())


@pytest.mark.parametrize("envelope", [None, {"reason": "quota"}])
def test_no_continuation_line_without_a_branch_verdict(envelope):
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, _task(envelope))
    assert "--from" not in rendered and "Start your worktree" not in rendered and "continue it" not in rendered


@pytest.mark.feature("continued-code-prompt-uses-prepare")
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_the_code_continuation_line_leaves_the_branch_decision_to_prepare(kind: str) -> None:
    assert prompt.continuation_lines({**_task(CONTINUED), "kind": kind}) == [
        "Your predecessor's branch engineer-a1b2c3-0001 is on the remote at 4f2a9c0. The worktree preparation "
        "command below starts from dev if its work has landed and continues the branch otherwise."
    ]


@pytest.mark.feature("continued-code-prompt-uses-prepare")
@pytest.mark.parametrize("kind", ["troubleshoot", "tune", "ops"])
def test_the_non_code_continuation_line_keeps_the_branch_its_head_and_the_push(kind: str) -> None:
    assert prompt.continuation_lines({**_task(CONTINUED), "kind": kind}) == [
        "Your predecessor's branch engineer-a1b2c3-0001 is on the remote at 4f2a9c0: continue it. The worktree "
        "step below cuts your worktree from it; push with git push -u origin HEAD:engineer-a1b2c3-0001 so its "
        "commits and its pull request carry on."
    ]


def test_the_fresh_line_carries_the_recorded_reason():
    assert prompt.continuation_lines(_task(FRESH)) == [
        "Start your worktree fresh from dev: branch engineer-a1b2c3-0001 is not on the remote."
    ]


def test_the_prompt_places_the_continuation_line_before_the_seat_history() -> None:
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, _task(CONTINUED))
    line = prompt.continuation_lines(_task(CONTINUED))[0]
    assert rendered.index(line) < rendered.index("carries what earlier occupants left")


def _reclaimed(verdict):
    task = {key: value for key, value in _task().items() if key != "handoff"}
    return {**task, "reclaim": {key: verdict[key] for key in RECLAIM_KEYS}}


RECLAIM_KEYS = ("remote_branch", "remote_head", "continue_from", "fresh_reason")


@pytest.mark.feature("continued-code-prompt-uses-prepare")
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_reclaimed_task_prepares_its_worktree_without_forcing_the_retired_branch(kind: str) -> None:
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, {**_reclaimed(CONTINUED), "kind": kind})
    assert "2. Prepare your task worktree: agentihooks swarm sw prepare " in rendered
    assert "wt.sh new engineer-a1b2c3-0002 --from origin/engineer-a1b2c3-0001" not in rendered
    assert "git push -u origin HEAD:engineer-a1b2c3-0001" not in rendered


def test_a_reclaimed_task_with_no_pushed_branch_starts_fresh_and_reads_why():
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, _reclaimed(FRESH))
    assert "Start your worktree fresh from dev: branch engineer-a1b2c3-0001 is not on the remote." in rendered
    assert "--from" not in rendered


def test_a_handoff_envelope_wins_over_a_reclaim() -> None:
    rendered = prompt.build("sw", "/repo", "eng", SUCCESSOR, {**_task(CONTINUED), "reclaim": FRESH})
    assert "agentihooks swarm sw prepare " in rendered
    assert "Your predecessor's branch engineer-a1b2c3-0001 is on the remote at 4f2a9c0." in rendered
    assert "Start your worktree fresh" not in rendered


class TestReclaimAfterARetirement(WtBase):
    @pytest.mark.feature("continued-code-prompt-uses-prepare")
    def test_a_reclaim_after_a_retirement_with_a_pushed_commit_starts_on_that_commit(self) -> None:
        store, ledger, runtime, first = self._first_life()
        made = self.run_wt("new", first.replace("@", "-"))
        self.assertEqual(made.returncode, 0, made.stderr)
        mine = made.stdout.strip().splitlines()[-1]
        Path(mine, "work.txt").write_text("done\n")
        subprocess.run(["git", "-C", mine, "add", "work.txt"], check=True, env=self.gitenv)
        subprocess.run(["git", "-C", mine, "commit", "-qm", "finished work"], check=True, env=self.gitenv)
        subprocess.run(["git", "-C", mine, "push", "-qu", "origin", "HEAD"], check=True, env=self.gitenv)

        rendered, successor, task = self._reclaim(store, ledger, runtime, first)
        self.assertIn("agentihooks swarm sw prepare ", rendered)
        self.assertEqual(self._head(self._cut(rendered, successor, task)), self._head(mine))

    def test_a_reclaim_after_a_retirement_that_never_pushed_starts_fresh_and_records_why(self) -> None:
        store, ledger, runtime, first = self._first_life()
        rendered, successor, task = self._reclaim(store, ledger, runtime, first)
        why = f"no earlier life pushed a branch: checked {first.replace('@', '-')} on the remote"
        self.assertIn(f"Start your worktree fresh from dev: {why}.", rendered)
        dev = subprocess.run(
            ["git", "-C", str(self.primary), "rev-parse", "origin/dev"], capture_output=True, text=True
        )
        self.assertEqual(self._head(self._cut(rendered, successor, task)), dev.stdout.strip())

    def _first_life(self):
        from tests.store_double import StoreDouble
        from tests.swarm.test_tick import FakeRuntime, tasks

        store = RedisStore(StoreDouble())
        store.create(SwarmConfig("sw", str(self.primary), 1, 1))
        ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
        self._seat(store, ledger, runtime, 1_000)
        tick("sw", store, ledger, runtime, now_ms=1_000)
        return store, ledger, runtime, runtime.spawned[-1][1]

    def _seat(self, store: RedisStore, ledger: Any, runtime: Any, at: int) -> None:
        """Seats an owner on t1 through hub admission on the tick's own hive at ``at`` and logs it in ``runtime`` as
        the removed tick spawn did: its name in ``spawned`` and the admitted launch task in ``tasks``."""
        from scripts.hub import admission
        from scripts.swarm import readiness
        from tests.helpers.seat import seat_owner

        generation = readiness.generation(ledger.task("sw", "t1"))
        owner = seat_owner(store, ledger, runtime, "t1", at)
        admitted = json.loads(store.redis.get(store.key("sw", admission.ADMITTED, "t1", str(generation))))
        runtime.spawned.append((owner.lane, owner.name, "t1"))
        runtime.tasks.append(admitted["task"])

    def _reclaim(self, store: RedisStore, ledger: Any, runtime: Any, first: str) -> tuple[str, str, dict[str, Any]]:
        runtime.live.discard(first)
        tick("sw", store, ledger, runtime, now_ms=2_000 + STARTUP_GRACE_MS)
        self._seat(store, ledger, runtime, 2_000 + STARTUP_GRACE_MS)
        successor = runtime.spawned[-1][1]
        self.assertNotEqual(successor, first)
        task = {"title": "task", "description": "task", **runtime.tasks[-1]}
        return prompt.build("sw", str(self.primary), "eng", successor, task), successor, task

    def _cut(self, rendered: str, name: str, task: dict[str, Any]) -> str:
        if "2. Prepare your task worktree: agentihooks swarm sw prepare " in rendered:
            return _prepare(self, name, task)
        plain, rest = re.search(r"wt\.sh new (\S+)( --from \S+)?", rendered).groups()
        cut = self.run_wt("new", plain, *(rest.split() if rest else []))
        self.assertEqual(cut.returncode, 0, cut.stderr)
        return cut.stdout.strip().splitlines()[-1]

    def _head(self, worktree):
        return subprocess.run(
            ["git", "-C", worktree, "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()


class TestHandoffOnAPushedBranch(WtBase):
    @pytest.mark.feature("continued-code-prompt-uses-prepare")
    def test_the_successor_worktree_head_equals_the_predecessor_head(self) -> None:
        from tests.store_double import StoreDouble

        made = self.run_wt("new", "engineer-a1b2c3-0001")
        self.assertEqual(made.returncode, 0, made.stderr)
        mine = made.stdout.strip().splitlines()[-1]
        git = ["git", "-C", mine]
        (self.worktree_root / "primary" / "engineer-a1b2c3-0001" / "work.txt").write_text("done\n")
        subprocess.run([*git, "add", "work.txt"], check=True, env=self.gitenv)
        subprocess.run([*git, "commit", "-qm", "finished work"], check=True, env=self.gitenv)
        subprocess.run([*git, "push", "-qu", "origin", "HEAD"], check=True, env=self.gitenv)
        head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

        store = RedisStore(StoreDouble())
        store.create(SwarmConfig("sw", str(self.primary), 1, 1))
        agent = AgentRecord(PREDECESSOR, "eng", "t1", seat="eng-1@sw")
        handed = envelope(store, "sw", agent, "recycle", [{"id": "t1", "phase": "p1"}], 0)
        self.assertEqual((handed["remote_head"], handed["continue_from"]), (head, "origin/engineer-a1b2c3-0001"))

        theirs = self._successor(SUCCESSOR, handed)
        self.assertEqual(self._head(theirs), head)

        subprocess.run(
            ["git", "-C", theirs, "commit", "-q", "--allow-empty", "-m", "more"], check=True, env=self.gitenv
        )
        upstream = subprocess.run(
            ["git", "-C", theirs, "rev-parse", "--abbrev-ref", "@{upstream}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(upstream, "origin/engineer-a1b2c3-0001")
        subprocess.run(
            ["git", "-C", theirs, "push", "-qu", "origin", f"HEAD:{upstream.removeprefix('origin/')}"],
            check=True,
            env=self.gitenv,
        )
        again = envelope(store, "sw", AgentRecord(SUCCESSOR, "eng", "t1", seat="eng-1@sw"), "recycle", [], 0)
        self.assertEqual((again["remote_branch"], again["remote_head"]), ("engineer-a1b2c3-0001", self._head(theirs)))
        third = self._successor("engineer@a1b2c3-0003", again)
        self.assertEqual(self._head(third), self._head(theirs))

    def _successor(self, name: str, handed: dict[str, Any]) -> str:
        task = _task(handed)
        rendered = prompt.build("sw", str(self.primary), "eng", name, task)
        self.assertIn("2. Prepare your task worktree: agentihooks swarm sw prepare ", rendered)
        return _prepare(self, name, task)

    def _head(self, worktree):
        return subprocess.run(
            ["git", "-C", worktree, "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
