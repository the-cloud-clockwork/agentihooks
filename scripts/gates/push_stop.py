"""The Stop gate that keeps a swarm worker's work on origin: it pushes the task branch itself unless its swarm's pause
or panic holds or the task pull request's checks run with none red, which passes the stop naming the checks as the wait, then
refuses the stop over uncommitted changes, a push origin refused, or pushed work with no pull request and no
ledger line since the push, unless any declared wait during that panic, a checked wait on another task not yet done,
or one on the merge of a pull request still open, holds it."""

import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.config import CONDITIONS_TIMEOUT_SEC
from scripts import owned_launches
from scripts.gates.base import Call, Decision, Who
from scripts.swarm.naming import lane_of, plain
from scripts.swarm_ledger import ledger_kinds

if TYPE_CHECKING:
    from collections.abc import Callable

    from scripts.swarm.ledger_events import PullRequest

WORKERS = frozenset({"eng", "ci", "review"})
TEMPLATE = (
    "You cannot leave uncommitted or unpushed changes. Commit them now. If the task is done, land it on "
    "dev as your opening prompt says. If not, update the task and record progress through the swarm API."
)
PROGRESS = (
    "Pushed work has no recorded progress since the push. "
    'Run agentihooks swarm {swarm} progress --doing "Describe current work" --ends-when "Describe completion". '
    "A checks wait does not waive recording progress."
)
SENDER = "swarm"
SETTLED = "a later stop passed with the work committed, on origin and recorded"
PUSHED = "pushed"
GITHUB_RE = re.compile(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$")
REFLOG_RE = re.compile(r"\{(\d+)\}")
PUSH_ENTRY = "^update by push"
GIT_TIMEOUT_S = 60
# Measured: a GitHub push takes up to 2.3 s, the ledger write after it up to 0.52 s and the hook's startup up to 0.23 s.
RESERVE_S = 3.5
FLOOR_S = 1.0
PREPUSH = Path("scripts") / "ci_prepush" / "__init__.py"
GATE_FAILED = (
    "The pre push gate failed in {path}, so the stop hook did not push it. "
    "Run python -m scripts.ci_prepush there, fix what fails and commit."
)
GATE_SLOW = (
    "The pre push gate did not finish in {seconds:g} s in {path}, so the stop hook did not push it. "
    "Run python -m scripts.ci_prepush there and commit."
)
GATE_LATE = (
    "The stop hook had too little time left to run the pre push gate in {path}, so it did not push it. "
    "Run python -m scripts.ci_prepush there and commit."
)
PUSH_LATE = "The stop hook had too little time left to push {path}, so it did not push it. Push it yourself."
PANIC_HELD = "Swarm panic holds, so the stop hook pushes nothing and did not push {path}."
PAUSED_HELD = "The swarm is paused, so the stop hook keeps committed work local and did not push {path}."
CHECKS = (
    "Checks still run on {url} and none is red, so the stop hook did not push: a push now cancels them. "
    "Wait with agentihooks swarm {swarm} wait --on checks {url}, then push once they resolve."
)


@dataclass(frozen=True)
class Tree:
    path: Path
    branch: str
    dirty: bool
    unpushed: int
    own: int


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT_S)


def count(path, *args):
    done = git(path, "rev-list", "--count", *args)
    return int(done.stdout) if done.returncode == 0 else 0


def inspect(path, own):
    """The worktree's state, or None when it is not on one of the agent's own branches."""
    branch = git(path, "branch", "--show-current").stdout.strip()
    if not own.fullmatch(branch):
        return None
    return Tree(
        path,
        branch,
        bool(git(path, "status", "--porcelain").stdout.strip()),
        count(path, "HEAD", "--not", "--remotes=origin"),
        count(path, "HEAD", "--not", f"--exclude=origin/{branch}", "--remotes=origin"),
    )


def trees(root, name):
    own = re.compile(rf"{re.escape(plain(name))}(?:-\d+)?")
    found = (inspect(path, own) for path in sorted(Path(root).glob("*/*")) if own.fullmatch(path.name))
    return [tree for tree in found if tree is not None]


def bounded_git(path: Path, left: "Callable[[], float]", *args: str) -> str:
    seconds = min(GIT_TIMEOUT_S, left())
    if seconds < FLOOR_S:
        raise TimeoutError
    return subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True,
        text=True,
        timeout=seconds,
        check=True,
    ).stdout.strip()


def copy_number(tree: Tree, name: str) -> int:
    return 1 if tree.branch == plain(name) else int(tree.branch.rsplit("-", 1)[1])


def covered_copy(tree: Tree, found: list[Tree], name: str, left: "Callable[[], float]") -> bool:
    if tree.dirty or not tree.unpushed:
        return False
    candidates = [newer for newer in found if not newer.unpushed and copy_number(newer, name) > copy_number(tree, name)]
    if not candidates:
        return False
    try:
        common = bounded_git(tree.path, left, "rev-parse", "--path-format=absolute", "--git-common-dir")
        unpublished = set(bounded_git(tree.path, left, "rev-list", "HEAD", "--not", "--remotes=origin").split())
        for newer in candidates:
            if bounded_git(newer.path, left, "rev-parse", "--path-format=absolute", "--git-common-dir") != common:
                continue
            head = bounded_git(newer.path, left, "rev-parse", "HEAD")
            if bounded_git(newer.path, left, "rev-list", head, "--not", "--remotes=origin"):
                continue
            cherry = bounded_git(tree.path, left, "-c", "patchid.stable=true", "cherry", head, "HEAD")
            equivalent = {line[2:] for line in cherry.splitlines() if line.startswith("- ")}
            if unpublished and unpublished <= equivalent:
                return True
    except (OSError, subprocess.SubprocessError, TimeoutError, ValueError):
        return False
    return False


def run_metadata(endpoint: str, seconds: float) -> dict[str, Any]:
    import json

    from scripts.swarm import github_reads, run_wait, stack
    from scripts.tick.deadline import Deadline

    if run_wait.backing_off():
        return {}
    with github_reads.calling("push-stop"):
        body = stack.login_source_control().download(endpoint, deadline=Deadline.after(seconds))
    metadata = json.loads(body)
    return metadata if isinstance(metadata, dict) else {}


def gate_refusal(tree: Tree, budget: "Callable[[], float]") -> str | None:
    """Why the pre push gate keeps HEAD off origin, or None: a repo without one passes, a stamped HEAD is not rerun."""
    if not (tree.path / PREPUSH).is_file():
        return None
    from scripts.ci_prepush import passed

    if passed(tree.path):
        return None
    seconds = budget()
    if seconds < FLOOR_S:
        return GATE_LATE.format(path=tree.path)
    with owned_launches.waited(
        lambda: subprocess.Popen(
            [sys.executable, "-m", "scripts.ci_prepush"],
            cwd=tree.path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    ) as gate:
        try:
            code = gate.wait(seconds)
        except subprocess.TimeoutExpired:
            os.killpg(gate.pid, signal.SIGKILL)
            gate.wait()
            return GATE_SLOW.format(path=tree.path, seconds=round(seconds, 1))
    return None if code == 0 else GATE_FAILED.format(path=tree.path)


def push(tree: Tree, branch: str, seconds: float) -> bool:
    ref = f"refs/heads/{branch}"
    lease = [] if branch == tree.branch else [f"--force-with-lease={ref}"]
    command = ["git", "-C", str(tree.path), "push", *lease, "--set-upstream", "origin"]
    with owned_launches.waited(
        lambda: subprocess.Popen(
            [*command, f"refs/heads/{tree.branch}:{ref}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    ) as process:
        try:
            return process.wait(min(GIT_TIMEOUT_S, seconds)) == 0
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return False


def target(tree, task):
    """The retained pull request branch HEAD continues, as swarm publish pushes it, else the worktree's own branch."""
    from scripts.swarm.continuation import retained

    branch = retained(task)
    if not branch:
        return tree.branch
    continues = git(tree.path, "merge-base", "--is-ancestor", f"refs/remotes/origin/{branch}", "HEAD")
    return branch if continues.returncode == 0 else tree.branch


def pushed_at(path: Path, branch: str) -> int | None:
    """When the clone last pushed the branch to origin by its own reflog, in milliseconds, or None where it holds no
    push."""
    pushes = ("reflog", "show", "-1", f"--grep-reflog={PUSH_ENTRY}", "--date=unix", "--format=%gd")
    shown = git(path, *pushes, f"refs/remotes/origin/{branch}", "--")
    found = REFLOG_RE.search(shown.stdout)
    return int(found[1]) * 1000 if found else None


def record_text(remote, branch, head):
    found = GITHUB_RE.search(remote)
    if not found:
        return f"The stop hook pushed the task branch {branch} to origin"
    web = f"https://github.com/{found.group(1)}/{found.group(2)}"
    return f"The stop hook pushed the task branch {web}/tree/{branch} with its head at {web}/commit/{head}"


def told(path: Path, branch: str, head: str, now: int) -> str:
    """The line that tells an agent of a push it did not type, with the second its next one is let through."""
    from hooks.context.prepush_guard import push_spacing

    pushed = (pushed_at(path, branch) or now) // 1000
    after = time.strftime("%H:%M:%S", time.gmtime(pushed + push_spacing()))
    return f"The stop hook pushed commit {head[:10]} to {branch}. The next new commit may be pushed from {after} UTC."


def own_pull(tree, task):
    """Whether the task's pull request sits in the worktree's own repository; any counts for an origin off GitHub."""
    url = (task.get("pr_url") or "").lower()
    found = GITHUB_RE.search(git(tree.path, "remote", "get-url", "origin").stdout.strip())
    return bool(url) and (not found or f"github.com/{found[1]}/{found[2]}/pull/".lower() in url)


def spoke_since(events, name, at):
    return any(event.get("by") == name and event["at"] > at for event in events)


def read(ledger, slug):
    """The ledger document, or None while the ledger is unreachable: the push and the dirty check still run."""
    from scripts.swarm.store import SwarmError

    try:
        return ledger.state(slug)
    except SwarmError:
        return None


def default_root():
    return os.environ.get("WORKTREE_ROOT") or Path.home() / "dev" / "worktrees"


def is_notice(item):
    return item.sender == SENDER and (
        item.text == TEMPLATE
        or item.text.startswith(
            (
                "Pushed work has no recorded progress since the push.",
                TEMPLATE + " Pushed work has no recorded progress since the push.",
            )
        )
    )


def left(name, exit_text):
    """The close reason of a notice whose agent has gone, naming whether its branch reached origin."""
    found = trees(default_root(), name)
    if not found:
        return f"{name} {exit_text}; its worktree was not found, so whether its branch was pushed is unknown"
    held = [tree.branch for tree in found if tree.dirty or tree.unpushed]
    branches = ", ".join(held or [tree.branch for tree in found])
    return f"{name} {exit_text}; its branch {branches} was {'not ' if held else ''}pushed"


class PushStop:
    name = "push-stop"
    default_mode = "enforce"

    def __init__(
        self,
        connect: Any = None,
        ledger: Any = None,
        root: Any = None,
        now: Any = None,
        clock: Any = None,
        github: Any = None,
    ) -> None:
        self._connect, self._ledger, self._root, self._now, self._clock = connect, ledger, root, now, clock
        self._github = github
        # The hook process builds its gates right after its imports; the reserve covers the startup before this.
        self.started = self.clock()

    def matches(self, call):
        return not call.tool

    def decide(self, call: Call, who: Who, state: object) -> Decision:
        if not (who.pinned and who.task) or lane_of(who.name) not in WORKERS:
            return Decision()
        ledger = self.ledger()
        doc = read(ledger, who.swarm)
        task = next((t for t in doc["tasks"] if t.get("id") == who.task), None) if doc else {}
        if task is None or ledger_kinds.kind(task) == "plan":
            return Decision()
        store, progress, failed, found = self.connect(), False, [], trees(self.root(), who.name)
        found = [tree for tree in found if not covered_copy(tree, found, who.name, self.left)]
        frozen, reviewing = self.frozen(store, who.swarm), self.reviewing(call.session)
        paused = self.paused(store, who.swarm)
        dirty = any(tree.dirty for tree in found)
        holding = [tree for tree in found if tree.unpushed and own_pull(tree, task)]
        checks = self.checks(task) if holding else ""
        if holding and not checks:
            checks = self.waiting_checks(store, who, task, dirty)
        held = holding if checks else []
        owed = any(tree.dirty and not reviewing for tree in held)
        for tree in [tree for tree in found if tree not in held]:
            if tree.unpushed and (frozen or paused):
                failed.append((PANIC_HELD if frozen else PAUSED_HELD).format(path=tree.path))
            elif tree.unpushed and (refused := self.held(tree)):
                failed.append(refused)
            elif tree.unpushed and push(tree, branch := target(tree, task), self.left() + RESERVE_S - FLOOR_S):
                self.record(store, ledger, who, tree, branch)
            owed = owed or (tree.dirty and not reviewing) or (tree.unpushed and not self.on_origin(tree))
            pushed = doc and tree.own and not own_pull(tree, task) and self.on_origin(tree)
            run = self.waiting_run(store, who, tree) if pushed and not dirty else ""
            checks = checks or run
            progress = progress or (pushed and not run and self.unrecorded(store, doc, who, tree, task))
        if not (owed or progress):
            self.settle(store, who)
            return Decision(reason=CHECKS.format(url=checks, swarm=who.swarm)) if checks else Decision()
        if self.waiting(store, who, doc, task, dirty, frozen or (paused and not dirty)):
            return Decision()
        reason = " ".join(
            filter(None, [TEMPLATE if owed else "", PROGRESS.format(swarm=who.swarm) if progress else ""])
        )
        self.notify(store, who, reason)
        return Decision.deny(" ".join([reason, *failed]))

    def checks(self, task: Any) -> str:
        """The task pull request's link while its checks run and none is red, when the one push gate refuses a push,
        else ''."""
        from scripts.gates.one_push import finished, never_started

        url = str(task["pr_url"])
        pull = self.github()(url)
        if pull is None or finished(pull) or pull.queued or not pull.running:
            return ""
        return "" if never_started(pull) else url

    def waiting_checks(self, store: Any, who: Who, task: Any, dirty: bool) -> str:
        from scripts.swarm import idle

        held = idle.wait(store.redis, who.swarm, who.name)
        on = (held or {}).get("on") or {}
        if (
            dirty
            or not held
            or held["until"] <= self.now()
            or on.get("kind") != "checks"
            or on.get("target") != task.get("pr_url")
        ):
            return ""
        return self.checks(task)

    def waiting_run(self, store: Any, who: Who, tree: Tree) -> str:
        from scripts.swarm import idle, run_wait

        try:
            held = idle.wait(store.redis, who.swarm, who.name)
            on = (held or {}).get("on") or {}
            if not held or held["until"] <= self.now() or on.get("kind") != "checks":
                return ""
            remote = bounded_git(tree.path, self.left, "remote", "get-url", "origin")
            repository = GITHUB_RE.search(remote)
            head = bounded_git(tree.path, self.left, "rev-parse", "HEAD")
            for url in [on.get("target", ""), *on.get("next", [])]:
                run = run_wait.RUN_URL.fullmatch(url)
                if not run or not repository or run[1].lower() != f"{repository[1]}/{repository[2]}".lower():
                    continue
                seconds = self.left()
                if seconds < FLOOR_S:
                    return ""
                metadata = run_metadata(f"repos/{run[1]}/actions/runs/{run[2]}", seconds)
                source = metadata.get("repository")
                if (
                    metadata.get("head_sha") == head
                    and isinstance(source, dict)
                    and str(source.get("full_name", "")).lower() == run[1].lower()
                    and metadata.get("status") in ("queued", "in_progress", "waiting", "pending", "requested")
                ):
                    return url
        except (OSError, subprocess.SubprocessError, TimeoutError, ValueError, TypeError, KeyError):
            return ""
        return ""

    def held(self, tree):
        """Why HEAD stays off origin: its pre push gate refused, or less than the reserve is left for the push."""
        return gate_refusal(tree, self.left) or (PUSH_LATE.format(path=tree.path) if self.left() < 0 else None)

    def on_origin(self, tree):
        return count(tree.path, "HEAD", "--not", "--remotes=origin") == 0

    def frozen(self, store: Any, slug: str) -> bool:
        """Whether the swarm's panic holds, which denies every push but the fix; a Redis error reads as no panic."""
        from scripts.storage.errors import StoreError
        from scripts.swarm import panic

        try:
            return panic.state(store, slug) is not None
        except StoreError:
            return False

    def paused(self, store: Any, slug: str) -> bool:
        from scripts.storage.errors import StoreError

        try:
            return store.config(slug).state == "paused"
        except StoreError:
            return False

    def reviewing(self, session: str) -> bool:
        """Whether a live review helper of the stopping session still edits the worktree, so its changes are not
        owed as a commit until it ends."""
        from hooks.lifecycle import helpers

        return helpers.live(session)

    def waiting(self, store: Any, who: Any, doc: Any, task: Any, dirty: bool, frozen: bool) -> bool:
        """Whether a live checked wait holds the stop, so a refused push never deadlocks: any declared wait while
        the swarm's panic holds, one on another unfinished task, or one on the merge of a pull request still open,
        which a push would drop from the queue, while every change is committed."""
        from scripts.swarm import idle, waits

        held = idle.wait(store.redis, who.swarm, who.name)
        on = (held or {}).get("on") or {}
        if not (held and held["until"] > self.now()):
            return False
        if frozen:
            return True
        if on.get("kind") == "merge" and not dirty:
            pull = self.github()(on["target"])
            return pull is not None and pull.state == "OPEN"
        if not (doc and on.get("kind") == "task"):
            return False
        return waits.dependency(on, task, {row.get("id"): row for row in doc["tasks"]}, None)

    def unrecorded(self, store: Any, doc: Any, who: Any, tree: Tree, task: Any) -> bool:
        """Whether no line of the agent follows the worktree's last push, dated by the clone's own record of it, else
        by the push mark. That record holds whole seconds, so the push counts from the mark in its second, else from
        the second's end. An outcome of another kind recorded after the push answers for the line."""
        from scripts.gates.progress import Progress

        mark = Progress(store.redis, who.swarm).read(who.name)
        marked = mark.outcome == PUSHED
        pushes = [pushed_at(tree.path, branch) for branch in {tree.branch, target(tree, task)}]
        newest = max((at for at in pushes if at is not None), default=None)
        if not marked and (newest is None or mark.outcome_at > newest):
            return False
        if newest is None or (marked and mark.outcome_at // 1000 == newest // 1000):
            at = mark.outcome_at
        else:
            at = newest + 999
        return not spoke_since(doc.get("_meta", {}).get("events", []), who.name, at)

    def record(self, store: Any, ledger: Any, who: Who, tree: Tree, branch: str) -> None:
        from scripts.gates.progress import Progress
        from scripts.inbox.store import InboxStore
        from scripts.swarm.store import SwarmError

        remote = git(tree.path, "remote", "get-url", "origin").stdout.strip()
        head = git(tree.path, "rev-parse", "HEAD").stdout.strip()
        Progress(store.redis, who.swarm).outcome(who.name, PUSHED, self.now())
        InboxStore(store.redis).send(SENDER, who.name, told(tree.path, branch, head, self.now()), fyi=True)
        try:
            ledger.comment(who.swarm, who.task, record_text(remote, branch, head), by=SENDER)
        except SwarmError:
            pass

    def notify(self, store, who, text):
        from scripts.inbox.store import CLOSED, InboxStore

        inbox = InboxStore(store.redis)
        address = inbox.names.resolve(who.name)
        if not any(item.text == text and item.state not in CLOSED for item in inbox.inbox(address)):
            inbox.send(SENDER, address, text)

    def settle(self, store, who):
        from scripts.inbox.store import CLOSED, InboxStore

        inbox = InboxStore(store.redis)
        for item in inbox.inbox(inbox.names.resolve(who.name)):
            if is_notice(item) and item.state not in CLOSED:
                inbox.close(item.id, SENDER, "done", SETTLED)

    def root(self):
        return self._root or default_root()

    def connect(self):
        if self._connect:
            return self._connect()
        from scripts.swarm.store import connect

        return connect()

    def ledger(self):
        if self._ledger:
            return self._ledger()
        from scripts.swarm.ledger_client import LedgerClient

        return LedgerClient()

    def github(self) -> "Callable[[str], PullRequest | None]":
        from scripts.swarm.ledger_events import view

        return self._github or view

    def now(self):
        if self._now:
            return self._now()
        return int(time.time() * 1000)

    def clock(self):
        return self._clock() if self._clock else time.monotonic()

    def left(self):
        """Seconds a pre push gate may run: the Stop condition's time left after the reserve."""
        return self.started + CONDITIONS_TIMEOUT_SEC - self.clock() - RESERVE_S
