"""The one progress signal: each swarm agent's last outcome and the talk writes it made since, kept in Redis."""

import re
import subprocess
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

OUTCOME_COMMANDS = (
    ("pushed", re.compile(r"(?:^|[;&|(\n]\s*)git(?:\s+-C\s+\S+)?\s+push\b")),
    ("pull request opened", re.compile(r"(?:^|[;&|(\n]\s*)gh\s+pr\s+create\b")),
)
HELD = ("claimed", "pr")
HEAD = "head"
LOOKED = "head_looked"
LOOKUP_MS = 5 * 60_000
BRANCH_QUERY = """query($owner: String!, $name: String!, $branch: String!, $ref: String!) {
  repository(owner: $owner, name: $name) {
    ref(qualifiedName: $ref) { target { oid } }
    pullRequests(headRefName: $branch, states: OPEN, first: 1) { nodes { url } }
  }
}"""


@dataclass(frozen=True)
class Mark:
    outcome_at: int = 0
    outcome: str = ""
    talk: int = 0
    wrote_at: int = 0
    quiet: str = ""
    quiet_at: int = 0
    intent: str = ""
    worked_at: int = 0


def outcome_of(command: str | None) -> str:
    """The outcome a shell command is, empty when it is none."""
    return next((kind for kind, pattern in OUTCOME_COMMANDS if command and pattern.search(command)), "")


def _mark(raw: dict[str, str]) -> Mark:
    return Mark(
        int(raw.get("outcome_at") or 0),
        raw.get("outcome", ""),
        int(raw.get("talk") or 0),
        int(raw.get("wrote_at") or 0),
        raw.get("quiet", ""),
        int(raw.get("quiet_at") or 0),
        raw.get("intent", ""),
        int(raw.get("worked_at") or 0),
    )


class Progress:
    """Each swarm agent's progress mark, one Redis hash per agent."""

    def __init__(self, redis: Any, slug: str) -> None:
        self.redis, self.slug = redis, slug

    def key(self, agent: str) -> str:
        """The Redis key of the agent's progress hash."""
        from scripts.hive import scope

        return f"{scope.readings(self.redis, self.slug, agent)}:{self.slug}:progress:{agent}"

    def read(self, agent: str) -> Mark:
        """The agent's last outcome and its talk count since."""
        return _mark(self.redis.hgetall(self.key(agent)))

    def read_each(self, agents: list[str]) -> dict[str, Mark]:
        """``read`` of each of ``agents``, with their hosts read in one call and their marks in another."""
        from scripts.hive import scope

        if not agents:
            return {}
        prefixes = scope.all_readings(self.redis, self.slug, agents)
        with self.redis.pipeline(transaction=False) as pipe:
            for agent in agents:
                pipe.hgetall(f"{prefixes[agent]}:{self.slug}:progress:{agent}")
            raws: list[dict[str, str]] = pipe.execute()
        return {agent: _mark(raw) for agent, raw in zip(agents, raws, strict=True)}

    def talk(self, agent: str) -> int:
        """Count one talk write and return the count since the last outcome."""
        return int(self.redis.hincrby(self.key(agent), "talk"))

    def outcome(self, agent: str, kind: str, now_ms: int | None = None) -> None:
        """Record an outcome and reset the talk count."""
        at = int(time.time() * 1000) if now_ms is None else now_ms
        self.redis.hset(self.key(agent), mapping={"outcome_at": at, "outcome": kind, "talk": 0})

    def wrote(self, agent: str, at: int) -> None:
        """Record when the agent's progress file last changed on the machine it runs on."""
        self.redis.hset(self.key(agent), "wrote_at", at)

    def worked(self, agent: str, at: int) -> None:
        """Record when the agent's tool calls last kept bringing new results; no outcome, so the talk count stays."""
        self.redis.hset(self.key(agent), "worked_at", at)

    def flag(self, agent: str, reason: str, now_ms: int) -> None:
        """Mark the agent quiet, with the words its gate refuses with."""
        self.redis.hset(self.key(agent), mapping={"quiet": reason, "quiet_at": now_ms})

    def unflag(self, agent: str) -> None:
        """Take the quiet flag off the agent."""
        self.redis.hdel(self.key(agent), "quiet", "quiet_at")

    def judged(self, agent: str, verdicts: str) -> None:
        """Record the intent verdicts of the pull requests the agent holds, as ``intent_carry`` writes them."""
        self.redis.hset(self.key(agent), "intent", verdicts)

    def outcome_once(self, agent: str, kind: str, resolution: str, now_ms: int | None = None) -> bool:
        """Record an outcome unless this resolution was already recorded, True when it was recorded."""
        if self.redis.hget(self.key(agent), "resolved") == resolution:
            return False
        self.redis.hset(self.key(agent), "resolved", resolution)
        self.outcome(agent, kind, now_ms)
        return True


def checks_pass(
    redis: Any,
    slug: str,
    tasks: Iterable[dict[str, Any]],
    github: Callable[[str], Any],
    now_ms: int | None = None,
) -> list[str]:
    """Record each resolved pull request check result as an outcome of the task's claimant."""
    marks = Progress(redis, slug)
    stamped: list[str] = []
    for task in tasks:
        url, owner = task.get("pr_url"), task.get("claimed_by")
        if task.get("state") != "pr" or not (url and owner):
            continue
        found = github(url)
        if found is None or not found.resolved:
            continue
        verdict = "red" if found.red else "green"
        if marks.outcome_once(owner, "checks resolved", f"{url} {found.pushed_at} {verdict}", now_ms):
            stamped.append(f"checks resolved {verdict} on {url}, an outcome for {owner}")
    return stamped


def origin(path: str, run: Callable[..., Any] = subprocess.run) -> str:
    """The public address of the origin remote of the checkout at ``path``, empty where it has none or git is missing."""
    if not path:
        return ""
    try:
        done = run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return ""
    if done.returncode != 0:
        return ""
    from scripts.swarm import stack

    return stack.public_url(done.stdout.strip())


def branch_head(repo: str, branch: str) -> tuple[str, str] | None:
    """The newest commit of the branch on GitHub and its open pull request, empty where there is none, None unread."""
    from scripts.swarm import merge_queue, pr_wait
    from scripts.swarm.store import SwarmError

    found = pr_wait.GITHUB.search(repo)
    if not (found and branch):
        return None
    variables = {"owner": found[1], "name": found[2], "branch": branch, "ref": f"refs/heads/{branch}"}
    try:
        data = merge_queue.graphql(BRANCH_QUERY, variables)
    except SwarmError:
        return None
    repository = data.get("repository") or {}
    pulls = (repository.get("pullRequests") or {}).get("nodes") or []
    target = (repository.get("ref") or {}).get("target") or {}
    return target.get("oid") or "", pulls[0]["url"] if pulls else ""


def _facts(
    marks: Progress,
    owner: str,
    task: dict[str, Any],
    reads: tuple[Callable[[str], Any], Callable[[str, str], tuple[str, str] | None]],
    now_ms: int,
    repo: str,
) -> tuple[str, str] | None:
    """The head and pull request GitHub shows for the task now, None when it was not read this pass."""
    github, branch = reads
    url = task.get("pr_url") or ""
    if url:
        pull = github(url)
        return (pull.head, url) if pull is not None and pull.head else None
    where, stamp = task.get("branch_repo") or repo, f"{LOOKED}:{task['id']}"
    looked = marks.redis.hget(marks.key(owner), stamp)
    if not where or (looked and now_ms - int(looked) < LOOKUP_MS):
        return None
    marks.redis.hset(marks.key(owner), stamp, now_ms)
    from scripts.swarm import naming

    return branch(where, task.get("branch") or naming.plain(owner))


def _change(seen: str, task_id: str, head: str, url: str) -> list[str]:
    """The outcomes a move from the recorded ``seen`` fact to this head and pull request is, a push last."""
    known, _, rest = seen.partition(" ")
    if known != task_id:
        return []
    before, _, opened = rest.partition(" ")
    return [
        kind
        for kind, moved in (("pull request opened", url and not opened), ("pushed", head and head != before))
        if moved
    ]


def heads_pass(
    redis: Any,
    slug: str,
    tasks: Iterable[dict[str, Any]],
    github: Callable[[str], Any],
    now_ms: int,
    repo: str = "",
    branch: Callable[[str, str], tuple[str, str] | None] = branch_head,
) -> list[str]:
    """Record a new head or pull request GitHub shows for each held task as an outcome of its claimant, whatever
    harness or command pushed it; the first sight of a task is its baseline."""
    marks = Progress(redis, slug)
    stamped: list[str] = []
    for task in tasks:
        owner = task.get("claimed_by")
        if task.get("state") not in HELD or not owner:
            continue
        found = _facts(marks, owner, task, (github, branch), now_ms, repo)
        if found is None:
            continue
        head, url = found
        field = f"{HEAD}:{task['id']}"
        seen = redis.hget(marks.key(owner), field) or ""
        redis.hset(marks.key(owner), field, f"{task['id']} {head} {url}")
        for kind in _change(seen, task["id"], head, url):
            marks.outcome(owner, kind, now_ms)
            stamped.append(
                f"{kind} {head} on {url or task.get('branch') or 'its worktree branch'}, an outcome for {owner}"
            )
    return stamped
