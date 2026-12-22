"""The one push gate: a swarm worker opens its pull request once both reviews close and its work is on origin, and does
not push while that pull request's checks run unless one has already failed or the pull request conflicts with its
base, since a push cancels the running checks."""

import os
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from scripts.ci_lab.remote import checkout
from scripts.gates.base import Decision, Who
from scripts.gates.budget import Budget
from scripts.gates.identity import program_index, simple_commands
from scripts.gates.push_stop import GITHUB_RE, count, git
from scripts.gates.subagents import READERS, SubagentBudget
from scripts.swarm.naming import lane_of

if TYPE_CHECKING:
    from scripts.gates.verdicts import Verdicts
    from scripts.swarm.ledger_events import PullRequest

WORKERS = frozenset({"eng", "ci", "review"})
OPENS = (["pr", "create"], ["pr", "ready"])
DRAFTS = frozenset({"--draft", "-d", "--undo"})
NO_PUSH = frozenset({"--dry-run", "-n", "--delete", "-d"})
VALUED = frozenset({"-C", "-c"})
GH_VALUED = frozenset({"-R", "--repo"})
PUSH_VALUED = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
PULL_REPO = re.compile(r"github\.com/([^/]+/[^/]+)/pull/\d+")
MATCHED = re.compile(r"\bpush\b|\bpr\s+(?:create|ready)\b")
REDIRECT = re.compile(r"\d*&?[<>]+([^<>]*)")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
ASSIGNED = re.compile(r"[A-Za-z_]\w*=.*")
DECLARES = frozenset({"export", "declare", "typeset", "local", "readonly"})


def _git_args(here, args):
    while args and args[0].startswith("-"):
        for value in args[1:2] if args[0] == "-C" else ():
            here = here / Path(value).expanduser()
        args = args[2:] if args[0] in VALUED else args[1:]
    return here, args


def _gh_args(args):
    while args and args[0].startswith("-"):
        args = args[2:] if args[0] in GH_VALUED else args[1:]
    return args


def expand(word, assigned):
    """The word with each $NAME or ${NAME} put in from the command's assignments or the environment, empty when unset
    as the shell does; a command substitution stays as written."""
    return VARIABLE.sub(lambda m: assigned.get(m[1] or m[2], os.environ.get(m[1] or m[2], "")), word)


def actions(command, cwd):
    """Each pull request open and push the command runs, with the directory it runs in and its arguments."""
    here, assigned = Path(cwd or "."), {}
    for words in simple_commands(command):
        index = program_index(words)
        if index is None or words[index] in DECLARES:
            for name, value in (word.split("=", 1) for word in words if ASSIGNED.fullmatch(word)):
                assigned[name] = expand(value, assigned)
            continue
        program, rest = PurePosixPath(words[index]).name, words[index + 1 :]
        if program in ("cd", "pushd") and (dirs := [word for word in rest if word == "-" or word[:1] != "-"]):
            here = here / Path("$OLDPWD" if dirs[0] == "-" else expand(dirs[0], assigned)).expanduser()
        elif program == "gh" and _gh_args(rest)[:2] in OPENS and not DRAFTS.intersection(rest):
            yield "open", here, ()
        elif program == "git":
            where, args = _git_args(here, [expand(word, assigned) for word in rest])
            if args[:1] == ["push"] and not NO_PUSH.intersection(args):
                yield "push", where, args[1:]


def unsaved(path):
    """What of the checkout is not yet committed and on origin: '' when all of it is, or when it is no checkout."""
    status = git(path, "status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        return ""
    if status.stdout.strip():
        return "uncommitted changes"
    return "commits not on origin" if count(path, "HEAD", "--not", "--remotes=origin") else ""


def positionals(args: list[str]) -> list[str]:
    """The push's remote and refspecs: options, their values and shell redirections with their targets left out."""
    found, words = [], iter(args)
    for word in words:
        redirect = REDIRECT.fullmatch(word)
        if word in PUSH_VALUED or (redirect and not redirect[1]):
            next(words, None)
        elif not (redirect or word.startswith("-")):
            found.append(word)
    return found


def repo_of(path, args):
    """The repository a push writes: its remote argument as a URL or a remote name, origin when it names none."""
    remote = (positionals(args) or ["origin"])[0]
    url = remote if "/" in remote else git(path, "remote", "get-url", remote).stdout.strip()
    found = GITHUB_RE.search(url)
    return f"{found.group(1)}/{found.group(2)}".lower() if found else ""


def destinations(path, args):
    """The branches a push writes: each refspec's destination, the current branch for HEAD or no refspec."""
    current = git(path, "branch", "--show-current").stdout.strip()
    specs = positionals(args)[1:]
    ends = [spec.lstrip("+").rpartition(":")[2].removeprefix("refs/heads/") for spec in specs] or [""]
    return {current if end in ("", "HEAD") else end for end in ends}


def written(path: Path, args: list[str]) -> set[str]:
    """The branches a push writes on GitHub: its destinations, or for a push to the lab the branches its push options
    hand the relay to write on green."""
    if positionals(args)[:1] == [checkout.REMOTE]:
        return set(checkout.relayed(args))
    return destinations(path, args)


def open_refusal(slug: str, missing: list[str], held: str) -> str:
    owed: list[str] = []
    if missing:
        agents = "sub-agent" if len(missing) == 1 else "sub-agents"
        owed.append(f"launch the {' and '.join(missing)} {agents} on the committed diff and close its findings")
    if held:
        owed.append(f"commit and push the {held}")
    return (
        "agentihooks and agentihooks-bundle take no pull request into dev: land the branch as your opening prompt "
        "says. In any other repository open the pull request once review closes, so one push carries it: "
        f"{'; '.join(owed)}. A draft pull request "
        f'for a block stays allowed there: gh pr create --draft, then agentihooks swarm {slug} block "<why>"'
    )


def push_refusal(slug, url):
    return (
        f"checks still run on {url} and none is red: a push now cancels them. Wait with agentihooks swarm {slug} wait "
        f"--on checks {url}, then push once they resolve, or as soon as a check goes red"
    )


def queue_refusal(slug, url):
    return (
        f"{url} waits in the merge queue: a push now drops it. Dequeue first with agentihooks swarm {slug} merge "
        f"dequeue {url}, then push"
    )


def never_started(pull: "PullRequest") -> bool:
    """Whether the pull request's required workflow never started and no check waits on its head."""
    return not pull.started and not pull.required_pending and not pull.checks_pending


def finished(pull: "PullRequest") -> bool:
    """Whether a push no longer cancels checks worth waiting for: a closed pull request, a red or failed check on its
    head, or a head that conflicts with its base."""
    return pull.state != "OPEN" or pull.red or pull.head_red or pull.mergeable == "CONFLICTING"


class OnePush:
    name = "one-push"
    default_mode = "enforce"

    def __init__(self, ledger=None, github=None, target=None):
        self._ledger, self._github, self._target = ledger, github, target

    def matches(self, call):
        return call.tool == "Bash" and bool(MATCHED.search(call.command))

    def decide(self, call, who, state):
        if not (who.pinned and who.task) or lane_of(who.name) not in WORKERS:
            return Decision()
        cwd = Path(call.cwd) / Path(call.tool_input.get("workdir") or "").expanduser()
        for kind, where, args in actions(call.command, cwd):
            reason = self.opening(who, state, where) if kind == "open" else self.pushing(who, where, args)
            if reason:
                return Decision.deny(reason)
        return Decision()

    def opening(self, who: Who, state: "Verdicts", where: Path) -> str:
        missing = self.unread(who, state) if self.target() == "claude" else []
        held = unsaved(where)
        return (
            f"{open_refusal(who.swarm, missing, held)}. Checked worktree: {where.resolve()}" if missing or held else ""
        )

    def unread(self, who: Who, state: "Verdicts") -> list[str]:
        """The readers neither this machine's launch counters nor the task's review readers on the ledger hold; the
        ledger is read only when a counter here is missing, and an unreadable ledger leaves those readers missing."""
        from scripts.swarm import review_rounds
        from scripts.swarm.store import SwarmError

        budget = Budget(state.slug, SubagentBudget.name, state.home)
        missing = [name for name in READERS if not budget.spent(who.task, name)]
        if not missing:
            return missing
        try:
            ran = review_rounds.readers(self.ledger().task(who.swarm, who.task) or {})
        except (SwarmError, OSError):
            return missing
        return [name for name in missing if name not in ran]

    def pushing(self, who: Who, where: Path, args: list[str]) -> str:
        task = self.ledger().task(who.swarm, who.task) or {}
        found = PULL_REPO.search(str(task.get("pr_url")))
        if not found or (
            "$" not in str(where) and git(where, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true"
        ):
            return ""
        repo = repo_of(where, args)
        if repo and repo != found.group(1).lower():
            return ""
        targets = written(where, args)
        if not targets or (task.get("branch") and task["branch"] not in targets):
            return ""
        pull = self.github()(task["pr_url"])
        if pull is None or finished(pull):
            return ""
        if pull.queued:
            return queue_refusal(who.swarm, task["pr_url"])
        return push_refusal(who.swarm, task["pr_url"]) if pull.running and not never_started(pull) else ""

    def target(self):
        return self._target or os.environ.get("AGENTIHOOKS_TARGET") or "claude"

    def ledger(self):
        if self._ledger:
            return self._ledger()
        from scripts.swarm.ledger_client import LedgerClient

        return LedgerClient()

    def github(self):
        if self._github:
            return self._github
        from scripts.swarm.ledger_events import view

        return view
