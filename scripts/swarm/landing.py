"""Land a task worktree on dev in one command: fetch, rebase, prepush check and push, and again while dev moves."""

import io
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, redirect_stderr
from functools import partial
from pathlib import Path
from typing import Any

from hooks.context import blocker_window, swarm_heartbeat
from hooks.hook_manager import BlockAction, _check_shell_guards  # pyright: ignore[reportPrivateUsage]
from scripts import ci_prepush
from scripts.ci_prepush import type_proof
from scripts.gates import entry as gate_entry
from scripts.swarm import expert_commands, expert_launch, git_https, publish, publish_queue, stack
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, SwarmError

ATTEMPTS = 5
TYPED_PUSH = "git push origin HEAD:dev"
REASON_LINES = 40
Guard = Callable[[Path, str], None]


def land(
    slug: str, agent: AgentRecord, repo: str, ledger: LedgerClient, seated: Callable[[], None] | None = None
) -> dict[str, Any]:
    """Land the task worktree this command runs in, or the one the task owns, on dev while the agent holds the task.

    An expert claims no task: it lands its own worktree while seated, which raises once it lost its seat, passes.
    """

    def held() -> dict[str, Any]:
        if seated is None:
            return publish.task_row(slug, agent, ledger)
        seated()
        return {}

    root, primary, _ = publish.publishing_root(repo, held(), agent)
    if root is None:
        following = (
            f"agentihooks swarm {shlex.quote(slug)} prepare" if seated is None else "run land in your own worktree"
        )
        raise SwarmError(f"task worktree missing; Next: {following}")

    def guard(root: Path, slug: str) -> None:
        held()
        judge(root, slug)

    return onto_dev(root, publish.gate_python(primary), slug, guard=guard)


def command(store: Any, slug: str, agent: AgentRecord, worker: Callable[[], AgentRecord], repo: str) -> None:
    """Land for an expert by its seat and for anyone else by the claim of the worker, and print what landed."""
    if agent.lane == expert_launch.LANE:
        landed = land(slug, agent, repo, LedgerClient(), partial(expert_commands.lands, store, slug, agent))
    else:
        landed = land(slug, worker(), repo, LedgerClient())
    print(json.dumps(landed))


def onto_dev(
    root: Path, python: str, slug: str, attempts: int = ATTEMPTS, guard: Guard | None = None
) -> dict[str, Any]:
    """Rebase the worktree on dev, check it and push it, starting again at most attempts times while dev moves.

    A retry checks again only what the commits dev gained can have changed. A conflict, a red check, a finding of the
    type proof that still stands, a guard's refusal or a push refused with dev unmoved raises the reason, and nothing
    lands.
    """
    if publish.git(root, "status", "--porcelain", "--untracked-files=no"):
        raise SwarmError("commit or set aside the tracked changes first; land takes the committed HEAD")
    began, refused = time.monotonic(), ""
    steps: list[dict[str, float]] = []
    asked = _asked(root)
    fetched = _fetch(root)
    for attempt in range(1, attempts + 1):
        took: dict[str, float] = {"attempt": attempt, "fetch": fetched}
        steps.append(took)
        with _timed(took, "rebase"):
            _rebase(root)
        head = publish.git(root, "rev-parse", "HEAD")
        if _ancestor(root, head, ci_prepush.BASE):
            raise SwarmError("nothing to land: dev already holds every commit of this worktree")
        with _timed(took, "check"):
            _check(root, python, head)
        _unheld(root, asked)
        (guard or judge)(root, slug)
        with _timed(took, "push"):
            pushed = git_https.run(["git", "push", "origin", f"{head}:dev"], cwd=root)
        if pushed.returncode:
            refused = pushed.stderr.strip()
            fetched = _fetch(root)
        if not pushed.returncode or _ancestor(root, head, ci_prepush.BASE):
            return _landed(root, head, began, steps)
        if _ancestor(root, ci_prepush.BASE, head):
            raise SwarmError(f"the push to dev was refused and dev did not move: {refused}")
        print(f"land: dev moved during attempt {attempt} of {attempts}", file=sys.stderr, flush=True)
    raise SwarmError(f"dev moved during each of {attempts} attempts, so nothing landed; run land again. {refused}")


def _asked(root: Path) -> type_proof.Asked | None:
    """Ask GitHub for the type proof of HEAD, which the rebase of a landing replaces, or nothing off GitHub."""
    repository = publish_queue.github(publish.git(root, "remote", "get-url", "origin"))
    if repository is None:
        return None
    head, tree = publish.git(root, "rev-parse", "HEAD", "HEAD^{tree}").split()
    branch = ci_prepush._fragment_branch(root, ci_prepush.BASE)  # pyright: ignore[reportPrivateUsage]
    return type_proof.Asked(type_proof.Push(repository, head, tree, branch, True))


def _unheld(root: Path, asked: type_proof.Asked | None) -> None:
    """Raise the findings of the type proof that still stand in HEAD."""
    if asked and (standing := asked.standing(root, type_proof.READ_S)):
        named = "\n".join(standing)
        raise SwarmError(
            f"the type proof {asked.found[0][1]} holds this landing, nothing was pushed; repair each finding, or run "
            f"the proof again when another file repaired it:\n{named}"
        )


def _landed(root: Path, head: str, began: float, steps: list[dict[str, float]]) -> dict[str, Any]:
    try:
        swarm_heartbeat.outcome(_payload(root))
    except Exception as exc:
        print(f"land: the push landed but was not recorded on the swarm: {exc}", file=sys.stderr, flush=True)
    url = stack.public_url(publish.git(root, "remote", "get-url", "origin"))
    if (named := publish_queue.github(url)) is not None:
        url = f"https://github.com/{'/'.join(named)}"
    seconds = round(time.monotonic() - began, 1)
    return {"head": head, "commit": f"{url}/commit/{head}", "seconds": seconds, "attempts": steps}


@contextmanager
def _timed(took: dict[str, float], step: str) -> Generator[None]:
    since = time.monotonic()
    yield
    took[step] = round(time.monotonic() - since, 1)
    print(f"land: {step} took {took[step]}s", file=sys.stderr, flush=True)


def _fetch(root: Path) -> float:
    """Fetch dev, and main for the gate lint stage, and return the seconds it took.

    dev alone is fetched where the first call fails: the origin holds no main, or a parallel fetch in a worktree of the
    same clone took the ref they share.
    """
    since = time.monotonic()
    command = ["git", "fetch", "--no-tags", "origin", "dev"]
    if git_https.run([*command, "main"], cwd=root).returncode:
        publish.execute(command, root)
    return round(time.monotonic() - since, 1)


def _ancestor(root: Path, older: str, newer: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor", older, newer]
    return subprocess.run(command, cwd=root, capture_output=True).returncode == 0


def _rebase(root: Path) -> None:
    git = ["git", "-C", str(root)]
    done = subprocess.run([*git, "rebase", ci_prepush.BASE], capture_output=True, text=True)
    if not done.returncode:
        return
    unmerged = subprocess.run([*git, "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True)
    subprocess.run([*git, "rebase", "--abort"], capture_output=True)
    if not (names := unmerged.stdout.splitlines()):
        raise SwarmError(f"the rebase on dev failed: {done.stderr.strip() or done.stdout.strip()}")
    raise SwarmError(
        f"the rebase on dev conflicts in {', '.join(names)}; the worktree is back on its own head. "
        f"Next: git -C {shlex.quote(str(root))} rebase {ci_prepush.BASE}, resolve it, then land again"
    )


def _check(root: Path, python: str, head: str) -> None:
    """Run the worktree's own prepush check on head unless head already passed it for a landing."""
    if ci_prepush.lands(root):
        return
    command = [python, "-m", "scripts.ci_prepush", "--landing"]
    if not (root / "scripts" / "ci_prepush" / "__main__.py").is_file():
        command = [python, "-I", str(Path(__file__).with_name("publish_gate.py"))]
    done = subprocess.run(command, cwd=root, capture_output=True, text=True)
    if done.returncode:
        reason = "\n".join((done.stderr + done.stdout).strip().splitlines()[-REASON_LINES:])
        raise SwarmError(
            f"the prepush check is red on {head[:12]}, nothing was pushed; fix it on this rebased head:\n{reason}"
        )
    ci_prepush.show_warnings(done.stdout)
    if not ci_prepush.passed(root) or publish.git(root, "rev-parse", "HEAD") != head:
        raise SwarmError("the committed HEAD has no passing prepush evidence")


def _payload(root: Path) -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": f"cd {shlex.quote(str(root))} && {TYPED_PUSH}"},
        "cwd": str(root),
        "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID", ""),
    }


def judge(root: Path, slug: str) -> None:
    """Have every guard that judges a typed push to dev judge this one, and raise its refusal."""
    payload = _payload(root)
    if held := blocker_window.held_push(str(root), "dev", slug):
        raise SwarmError(held)
    try:
        _check_shell_guards(payload)
    except BlockAction as blocked:
        raise SwarmError(str(blocked)) from blocked
    reason = io.StringIO()
    with redirect_stderr(reason):
        refused = gate_entry.main(["quiet", "one-push"], stdin=io.StringIO(json.dumps(payload)))
    if refused:
        raise SwarmError(reason.getvalue().strip())
