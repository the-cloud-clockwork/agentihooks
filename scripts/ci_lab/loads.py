"""The loads a refused head asks of the node cache: the packages of its own lock and of its base's, so it is graded
without dev carrying them first.

`ask` keeps what a refused head of the repository needs, `respond` tells each node's warmer which loads it has not
answered and takes its answer, and `due` grades the head again once every live node holds the packages. A head is
tried `TRIES` times, after which its refusal stands. `Packages` reads a head's lock and answers nothing for a head that
is not the repository's own, since every worker of a node shares the cache.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.pass_times import step
from scripts.ci_lab.remote.post_receive import GRADE_REFS
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import DEV_REF
from scripts.ci_mutation.stats_cache import EXCLUDES, LOCKFILE

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler, State
    from scripts.ci_lab.worktrees import Mirror

__all__ = ["PATH", "TRIES", "Packages", "ask", "due", "request", "respond"]

PATH = "/loads"
LOADS = f"{PREFIX}loads"
ANSWERS = f"{PREFIX}load-answers"
NODES = f"{PREFIX}load-nodes"
TRIES = 2
HELD = 8
NODE_MS = 5 * 60 * 1000
LOAD_MS = 15 * 60 * 1000
KEPT_MS = 24 * 60 * 60 * 1000
GIT_TIMEOUT_S = 30.0
BRANCHES = "refs/heads/"
MERGE_QUEUE = "refs/heads/gh-readonly-queue/"
PULLS = "refs/pull/*/head"
NODE = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
LOADED, FAILED = "loaded", "failed"

Caches = dict[str, dict[str, str]]


def _texts(value: object) -> list[str]:
    items = cast("list[object]", value) if isinstance(value, list) else []
    return [item for item in items if isinstance(item, str)]


def _project(text: str) -> str:
    """Return the dependency lists of a pyproject as JSON, and nothing else it holds."""
    project: dict[str, Any] = tomllib.loads(text).get("project", {})
    extras: dict[str, Any] = project.get("optional-dependencies", {})
    lists = {name: _texts(listed) for name, listed in extras.items()}
    return json.dumps({"name": project["name"], "dependencies": _texts(project.get("dependencies")), "extras": lists})


@dataclass(frozen=True)
class Packages:
    """What the environment of a head's units is built from, read from the repository's git mirror."""

    mirror: Callable[[str], Mirror]

    def __call__(self, repo: str, head: str, ref: str, commits: Sequence[str]) -> Caches:
        """Return the lock, excludes and dependency lists of each commit by the digest its venv is keyed on; nothing
        for a head that is not the repository's own or whose files cannot be read."""
        try:
            mirror = self.mirror(repo)
            if not self._own(mirror, repo, head, ref):
                return {}
            return dict(self._read(mirror, commit) for commit in commits)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, AttributeError):
            return {}

    def _own(self, mirror: Mirror, repo: str, head: str, ref: str) -> bool:
        """Return whether a head is the repository's own: the tip of one of its branches, the head of a gate run the
        dev branch reaches, or a push to a lab grade ref that is no pull request's head. A merge queue branch may hold
        a fork's commits, so it counts for none."""
        argv = ["git", "ls-remote", repo, f"{BRANCHES}*", PULLS]
        listing = subprocess.run(
            argv, env=mirror.environ, capture_output=True, text=True, check=True, timeout=GIT_TIMEOUT_S
        )
        tips = {name: sha for sha, name in map(str.split, listing.stdout.splitlines())}
        named = [name for name, sha in tips.items() if sha == head]
        if any(name.startswith(BRANCHES) and not name.startswith(MERGE_QUEUE) for name in named):
            return True
        if ref == DEV_REF and DEV_REF in tips:
            mirror.fetch(tips[DEV_REF])
            reached = ["git", "-C", str(mirror.store), "merge-base", "--is-ancestor", head, tips[DEV_REF]]
            return subprocess.run(reached, capture_output=True, timeout=GIT_TIMEOUT_S).returncode == 0
        return ref.startswith(GRADE_REFS) and not named

    def _read(self, mirror: Mirror, commit: str) -> tuple[str, dict[str, str]]:
        def show(path: str, needed: bool = True) -> bytes:
            argv = ["git", "-C", str(mirror.store), "show", f"{commit}:{path}"]
            return subprocess.run(argv, capture_output=True, check=needed, timeout=GIT_TIMEOUT_S).stdout

        lock, excludes = show(str(LOCKFILE)), show(str(EXCLUDES), needed=False)
        texts = {
            "lock": lock.decode(),
            "excludes": excludes.decode(),
            "project": _project(show("pyproject.toml").decode()),
        }
        return hashlib.sha256(lock + excludes).hexdigest(), texts


def request(state: State, again: bool) -> GradeRequest:
    """Return the scheduler's own request to grade a grade's head once more, past its stored verdicts when again. A
    grade that selected the full scope is a plant's."""
    return GradeRequest(
        state.repo,
        state.head,
        state.base,
        Priority(state.tier),
        "scheduler",
        again,
        plant=state.outputs.get("select", {}).get("scope") == "full",
        pull_number=state.pull_number,
        promotion=state.promotion,
        gate=state.ref == DEV_REF,
        asked_ms=state.asked_ms,
    )


def _load(held: Mapping[str, Any]) -> str:
    return f"{held['head']}-{held['tries']}"


def _asked(client: Any) -> dict[str, dict[str, Any]]:
    return {name: json.loads(raw) for name, raw in sorted(client.hgetall(LOADS).items())}


def _keep(client: Any, held: Mapping[str, Any]) -> None:
    client.hset(LOADS, f"{held['repo']}|{held['head']}", json.dumps(held))


def _forget(client: Any, name: str, held: Mapping[str, Any]) -> None:
    client.hdel(LOADS, name)
    if gone := [field for field in client.hkeys(ANSWERS) if field.startswith(f"{held['head']}-")]:
        client.hdel(ANSWERS, *gone)


def ask(scheduler: Scheduler, states: Sequence[State]) -> int:
    """Ask the node cache for the packages of a refused head's grades, so each is graded again, and return which try
    this is; 0 when nothing is asked: a head that is not the repository's own, one tried `TRIES` times, or `HELD`
    heads still loading."""
    source, client, first = scheduler.ports.packages, scheduler.client, states[0]
    if source is None:
        return 0
    runs = [state.run for state in states]
    asked = _asked(client)
    held = asked.get(f"{first.repo}|{first.head}")
    if held is not None and held["open"]:
        _keep(client, {**held, "runs": list(dict.fromkeys([*held["runs"], *runs]))})
        return int(held["tries"])
    tries = 0 if held is None else int(held["tries"])
    if tries >= TRIES:
        return 0
    if held is None and len(asked) >= HELD:
        closed = [name for name in asked if not asked[name]["open"]]
        if not closed:
            return 0
        oldest = min(closed, key=lambda name: asked[name]["since"])
        _forget(client, oldest, asked[oldest])
    commits = dict.fromkeys(commit for state in states for commit in (state.head, state.graded_commit) if commit)
    caches = source(first.repo, first.head, first.ref, list(commits))
    if not caches:
        return 0
    bases = dict.fromkeys(state.base for state in states)
    caches = {**source(first.repo, first.head, first.ref, list(bases)), **caches}
    entry = {"repo": first.repo, "head": first.head, "tries": tries + 1, "since": 0, "open": True, "runs": runs}
    _keep(client, {**entry, "caches": caches})
    return tries + 1


def _nodes(client: Any, now_ms: int) -> list[str]:
    """Return the nodes whose warmer asked within `NODE_MS`, forgetting the others."""
    seen = {node: int(at) for node, at in client.hgetall(NODES).items()}
    if gone := [node for node, at in seen.items() if now_ms - at > NODE_MS]:
        client.hdel(NODES, *gone)
    return sorted(set(seen) - set(gone))


def _again(scheduler: Scheduler, held: Mapping[str, Any], now_ms: int) -> list[str]:
    """Hold the head of each refused grade as a rerequest does, but one whose lane moved on to another grade or
    head."""
    from scripts.ci_lab import scheduler as s

    actions: list[str] = []
    for run in held["runs"]:
        state = scheduler.grade(run)
        if state is None or state.superseded:
            continue
        name = f"{state.repo}|{state.lane}|{state.tier}"
        if scheduler.client.get(s.LANES + name) != run or scheduler.client.hget(s.WAITING, name) is not None:
            actions.append(f"left {run} refused: its lane moved on")
            continue
        scheduler.hold(request(state, again=True), state.lane, state.ref, now_ms)
        actions.append(f"grading {held['head']} again: the node cache holds its packages")
    return actions


def _settle(scheduler: Scheduler, held: dict[str, Any], now_ms: int) -> list[str]:
    """Grade a head again once every live node loaded it; a node that failed, or no full answer within `LOAD_MS`,
    spends the try."""
    client, load = scheduler.client, _load(held)
    answers = client.hgetall(ANSWERS)
    found = {answers.get(f"{load}|{digest}|{node}") for node in _nodes(client, now_ms) for digest in held["caches"]}
    if found == {LOADED}:
        _keep(client, {**held, "open": False})
        return _again(scheduler, held, now_ms)
    if (not found or None in found) and now_ms - held["since"] < LOAD_MS:
        return []
    if held["tries"] < TRIES:
        _keep(client, {**held, "tries": held["tries"] + 1, "since": now_ms})
        return [f"loading the packages of {held['head']} once more"]
    _keep(client, {**held, "open": False})
    return [f"gave up loading the packages of {held['head']}: its refusal stands"]


@step("loads")
def due(scheduler: Scheduler, now_ms: int) -> list[str]:
    """Advance every load asked, forgetting one `KEPT_MS` after it was asked, and return the actions taken."""
    actions: list[str] = []
    for name, held in _asked(scheduler.client).items():
        if not held["since"]:
            held["since"] = now_ms
            _keep(scheduler.client, held)
            actions.append(f"asked the node cache for the packages of {held['head']}, try {held['tries']} of {TRIES}")
        if held["open"]:
            actions.extend(_settle(scheduler, held, now_ms))
        elif now_ms - held["since"] > KEPT_MS:
            _forget(scheduler.client, name, held)
    return actions


def _wanted(client: Any, node: str) -> dict[str, Any]:
    asked, answers = _asked(client).values(), client.hgetall(ANSWERS)
    wanted = [
        {"load": _load(held), "digest": digest, **texts}
        for held in asked
        if held["open"]
        for digest, texts in held["caches"].items()
        if f"{_load(held)}|{digest}|{node}" not in answers
    ]
    return {"keep": sorted({digest for held in asked for digest in held["caches"]}), "wanted": wanted}


def respond(client: Any, now_ms: int, method: str, query: str, raw: bytes) -> tuple[int, dict[str, Any]]:
    """Answer a node's warmer: GET with the loads it has not answered and every cache to keep, POST by keeping whether
    it loaded one of an open ask."""
    if method == "GET":
        node = parse_qs(query).get("node", [""])[0]
        if not NODE.fullmatch(node):
            return 400, {"error": "a load is asked for one node name"}
        client.hset(NODES, node, now_ms)
        return 200, _wanted(client, node)
    try:
        data: Any = json.loads(raw)
        node, load, digest, loaded = (data[name] for name in ("node", "load", "digest", "loaded"))
    except (ValueError, KeyError, TypeError):
        return 400, {"error": "bad request"}
    if not (isinstance(node, str) and NODE.fullmatch(node) and isinstance(loaded, bool)):
        return 400, {"error": "bad request"}
    if not any(held["open"] and _load(held) == load and digest in held["caches"] for held in _asked(client).values()):
        return 404, {"error": "no such load is asked"}
    client.hset(ANSWERS, f"{load}|{digest}|{node}", LOADED if loaded else FAILED)
    return 200, {"recorded": True}
