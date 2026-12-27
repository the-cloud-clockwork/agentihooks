"""The stop of landings: one record of the whole fleet that holds every landing on dev of the repositories it names.

It is read at the moment of a landing, so it holds an agent started after it too. It ends by itself at its end time, by
its own end and by the life of its key. The agents and tasks it exempts land through it, and a store that does not
answer holds nobody.
"""

import argparse
import json
import re
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from importlib import import_module
from typing import TYPE_CHECKING, Any

from scripts import ttl
from scripts.inbox.record_step import step
from scripts.swarm import naming, panic
from scripts.swarm.store import PREFIX, RedisStore, SwarmError, shared_client

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

KEY = f"{PREFIX}:{panic.FLEET}:landing-stop"
LONGEST_MS = 4 * 60 * 60 * 1000
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PULL = re.compile(r"https://github\.com/([^/]+/[^/]+)/pull/\d+")
STOPPED = "landings are stopped"
REFUSED = (
    "BLOCKED: {stopped} on {repository} until {until} by {by}: {reason}. Keep the work on your branch and land it after "
    "that time. If this landing is the repair, ask {by} to exempt you with agentihooks swarm <slug> landings exempt "
    "<your name or task>."
)
RUNNING = (
    "\nStop of landings: {stopped} on {repositories} from {since} until {until} by {by}: {reason}. Push nothing to dev "
    "there and merge no pull request into dev before that time. Exempt: {exempt}."
)
ONLY_MASTER = "only the master or the operator stops landings"


@dataclass(frozen=True)
class Stop:
    repositories: tuple[str, ...]
    since: int
    until: int
    reason: str
    by: str
    exempt: tuple[str, ...] = ()

    def shown(self) -> dict[str, Any]:
        """The record as the command prints it, with readable times."""
        return {**asdict(self), "since": clock(self.since), "until": clock(self.until)}


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def clock(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def current(redis: Any, now: int) -> Stop | None:
    """The stop that holds landings at now, or None once it ended or was lifted."""
    raw = redis.get(KEY)
    if raw is None:
        return None
    row: dict[str, Any] = json.loads(raw)
    stop = replace(Stop(**row), repositories=tuple(row["repositories"]), exempt=tuple(row["exempt"]))
    return stop if now < stop.until else None


def start(redis: Any, stop: Stop) -> None:
    """Record the stop; one that already runs is kept and refuses it."""
    if not redis.set(KEY, json.dumps(asdict(stop)), px=stop.until - stop.since, nx=True):
        running = current(redis, stop.since)
        held = f" until {clock(running.until)} by {running.by}" if running else ""
        raise SwarmError(f"a stop of landings already runs{held}; lift it first, or exempt an agent from it")


def exempt(redis: Any, names: Iterable[str], now: int) -> Stop:
    """Let more agents or tasks through the running stop, which keeps its end, in one write beside any other."""
    added = tuple(names)

    def body(commands: "Commands") -> Stop:
        running = current(commands, now)
        if running is None:
            raise SwarmError("no stop of landings runs")
        found = replace(running, exempt=tuple(sorted({*running.exempt, *added})))
        commands.set(KEY, json.dumps(asdict(found)), px=found.until - now)
        return found

    return step(redis, body, (KEY,))


def refusal(stop: Stop | None, repository: str, callers: Iterable[str]) -> str:
    """Why a landing on dev of repository waits, or nothing when no stop holds it or one of callers is exempt; an empty
    repository is one the landing does not name, which every stop holds."""
    if stop is None or (repository and repository.lower() not in stop.repositories):
        return ""
    if {naming.plain(caller) for caller in callers if caller} & {naming.plain(name) for name in stop.exempt}:
        return ""
    return REFUSED.format(
        stopped=STOPPED,
        repository=repository or "a repository this command does not name",
        until=clock(stop.until),
        by=stop.by,
        reason=stop.reason,
    )


def require(url: str, task: str) -> None:
    """Refuse a merge of the pull request into dev that the running stop holds for this session and for task; a store
    that fails lets it through."""
    from scripts.storage.errors import StoreError

    found, redis = PULL.match(url), shared_client()
    if found is None or redis is None:
        return
    try:
        stop = current(redis, now_ms())
    except StoreError:
        return
    base: Any = import_module("scripts.gates.base")
    who = base.Who.from_env()
    if held := refusal(stop, found[1], (who.name, who.task, task)):
        raise SwarmError(held)


def line(redis: Any, now: int) -> str:
    """The line of the seat brief that names a running stop, empty without one."""
    stop = current(redis, now)
    if stop is None:
        return ""
    return RUNNING.format(
        stopped=STOPPED,
        repositories=", ".join(stop.repositories),
        since=clock(stop.since),
        until=clock(stop.until),
        by=stop.by,
        reason=stop.reason,
        exempt=", ".join(stop.exempt) or "nobody",
    )


def planned(args: argparse.Namespace, by: str, now: int) -> Stop:
    """The stop the command line asks for."""
    if not args.lasts or not args.reason.strip():
        raise SwarmError("landings stop takes --for, such as 20m, and --reason")
    try:
        lasts = ttl.parse_ttl(args.lasts)
    except ttl.TtlError as error:
        raise SwarmError(str(error)) from error
    if lasts > LONGEST_MS:
        raise SwarmError("a stop of landings lasts at most 4 hours")
    if wrong := [name for name in args.repo if not REPOSITORY.fullmatch(name)]:
        raise SwarmError(f"{', '.join(wrong)} is no repository; name it as OWNER/NAME")
    repositories = tuple(sorted({name.lower() for name in args.repo or panic.REPOS}))
    return Stop(repositories, now, now + lasts, args.reason.strip(), by, tuple(sorted(set(args.exempt))))


def command(store: RedisStore, args: argparse.Namespace) -> None:
    """agentihooks swarm SLUG landings: show, stop, exempt or lift the stop of landings, and print it."""
    from scripts.swarm import cli

    redis: Any = getattr(store, "redis")
    now = now_ms()
    if args.action != "status":
        by = cli._master_or_operator(store, args, ONLY_MASTER)  # pyright: ignore[reportPrivateUsage]
        if args.action == "exempt" and not args.names or args.action != "exempt" and args.names:
            raise SwarmError("landings exempt takes the agents or tasks to let through, no other action takes names")
        if args.action == "stop":
            start(redis, planned(args, by, now))
        elif args.action == "exempt":
            exempt(redis, args.names, now)
        else:
            redis.delete(KEY)
    running = current(redis, now)
    print(json.dumps({"landings": "stopped", **running.shown()} if running else {"landings": "open"}))
