#!/usr/bin/env python3
"""Print one line per operator event on a ledger; the command an agent runs under Monitor.

Usage: watch_ledger.py <slug> [--as NAME] [--since-rev N] [--interval 3] [--all]

Follows the ledger server's event stream, reading the ledger in process when it opens or names a newer revision, and prints each event logged after
rev N (default: the rev at start; --as NAME: only those the owner rule gives NAME; --all: every event, agents'
too). A dropped stream reconnects after --interval seconds and replays from its cursor. On a remote host, such
as a hive worker, it reads the ledger in process every --interval seconds instead:

  OPERATOR rev=12 comment added on phases/p1 [c-1a2b]: "text"
  OPERATOR rev=13 comment edited on phases/p1 [c-1a2b] diff: "-old line\\n+new line"
  OPERATOR rev=14 comment deleted on phases/p1 [c-1a2b] was: "text"
  OPERATOR rev=15 answer added on questions/q3 [a-9f0e]: "text"
  OPERATOR rev=16 note added [n-77aa]: "text"
  OPERATOR rev=17 checked phases/p2
  OPERATOR rev=18 message added on chat [m-3c4d]: "text" | REPLY RULES: <chat_instructions>

plus `SEED_ERROR <message>` when the HTML seed stops parsing, `WARNING <message>` when a word limit is broken or a
read fails, and `STOPPED ledger watch: <reason>` before exit 1, or before exit 0 once the session that started it
is gone. Restart with --since-rev <last rev printed> to replay."""

import argparse
import atexit
import json
import os
import signal
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(1, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.inbox import seen  # noqa: E402
from scripts.swarm_ledger import (  # noqa: E402
    ledger_closed,
    ledger_link,
    ports,
)
from scripts.swarm_ledger import ledger_core as core  # noqa: E402
from scripts.swarm_ledger import ledger_gate as gate  # noqa: E402
from scripts.swarm_ledger.events import Expired, patch  # noqa: E402
from scripts.swarm_ledger.events import stream as events_stream  # noqa: E402

STREAM_TIMEOUT_S = 3 * events_stream.HEARTBEAT_S
READS = (
    "_meta.rev",
    "_meta.events",
    "_meta.events_trimmed",
    "_meta.members",
    "_meta.seed_error",
    "_meta.warnings",
    "chat_instructions",
)
BACKOFF_CAP_S = 30.0
REFUSALS = {401: None, 403: "forbidden", 404: "ledger_missing"}
PROC = Path("/proc")


def credentials(slug: str) -> dict[str, str]:
    """The credential headers the ledger server's event stream needs; none on a remote host, such as a hive worker,
    which reads the ledger in process and so never fetches an agent token."""
    if remote(slug):
        return {}
    from scripts.swarm_ledger import ledger

    return ledger.credentials(slug)


def stream(
    slug: str, cursor: str | None = None, headers: dict[str, str] | None = None
) -> Generator[tuple[str, Any, str | None]]:
    """Yield (event, data, cursor) from the ledger: one read in process on a remote host, such as a hive worker, else
    the ledger server's event stream; Expired when the cursor is gone."""
    if remote(slug):
        yield from polled(slug)
        return
    url, headers = request(slug, cursor, credentials(slug) if headers is None else headers)
    try:
        response = ledger_link.urlopen(urllib.request.Request(url, headers=headers), STREAM_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        if exc.code == 410:
            raise Expired from None
        raise
    with response:
        yield from events_stream.parse(line.decode() for line in response)


def request(slug, cursor, headers):
    """The events URL and headers: the credential headers, the stream Accept, and the cursor to resume after."""
    headers = {**headers, "Accept": "text/event-stream"}
    if cursor:
        headers["Last-Event-ID"] = cursor
    return f"{ledger_link.base()}/api/v1/ledgers/{urllib.parse.quote(slug, safe='')}/events", headers


def polled(slug: str) -> Iterator[tuple[str, dict[str, Any], None]]:
    """Yield once the ledger's stored generation, read in process over the shared database."""
    from scripts.swarm_ledger import storage

    yield "generation", {"generation": storage.default().generation(slug)}, None


def remote(slug: str) -> bool:
    """Whether this host reaches the ledger as a remote client, such as a hive worker."""
    return ledger_link.remote(slug=slug)


def say(text):
    print(text, flush=True)


class Watch:
    """What one watcher has printed so far, so a reconnect or reset never prints an event twice."""

    def __init__(self, args: Any, source: str, marks: Any) -> None:
        self.args, self.source, self.marks = args, source, marks
        self.state, self.since = None, args.since_rev
        self.generation: int | None = None
        self.seed_error, self.warned = None, []

    def live(self, meta: dict[str, Any]) -> frozenset[str] | None:
        """The live swarm agents, read only when a new operator write sits on a task this named watcher may own."""
        return ports.swarm().operator_mail.live_names(self.args.slug) if self.targets(meta) else None

    def targets(self, meta: dict[str, Any]) -> list[str]:
        """The tasks new operator writes sit on that this named watcher may own."""
        if self.args.all or not self.args.name:
            return []
        since = meta["rev"] if self.since is None else self.since
        fresh = (e for e in meta.get("events", []) if e.get("rev", 0) > since and e.get("by") == "operator")
        return sorted({target for e in fresh if (target := str(e.get("target"))).startswith("tasks/")})

    def read(self, name: str, data: dict[str, Any]) -> None:
        """Show a snapshot, or once the stored generation moved since the last showing, the parts this watcher prints
        from with the rows of the tasks new operator writes sit on."""
        from scripts.swarm_ledger import storage

        if name == "snapshot":
            self.show(data["ledger"])
        elif data["generation"] != self.generation:
            repository = storage.default()
            state = repository.read(self.args.slug, *READS)
            targets = self.targets(state["_meta"])
            tasks = repository.read(self.args.slug, *targets).get("tasks", []) if targets else []
            self.show({**state, "tasks": tasks})
            self.generation = data["generation"]

    def show(self, state: dict[str, Any]) -> None:
        if self.state is None:
            say(f"WATCHING {self.source} rev {state['_meta']['rev']}")
            if self.since is None:
                self.since = state["_meta"]["rev"]
        self.state = state
        meta, args = state["_meta"], self.args
        members, tasks = meta.get("members", {}), state.get("tasks", []) + ledger_closed.hidden_claims(state)
        live = self.live(meta)
        if meta.get("events_trimmed", self.since) > self.since:
            say(
                f"WARNING ledger history trimmed events after revision {self.since}"
                f" through revision {meta['events_trimmed']} before this watcher read them"
            )
        fresh = [
            e
            for e in meta.get("events", [])
            if e.get("rev", 0) > self.since
            and (
                args.all
                or (e.get("by") == "operator" and (not args.name or gate.owes(e, members, args.name, tasks, live)))
            )
        ]
        for event in seen.first_showing(self.marks, args.name, args.slug, fresh):
            say(line(event, state.get("chat_instructions") or core.DEFAULT_CHAT_INSTRUCTIONS))
        self.since = max(self.since, meta["rev"])
        if meta.get("seed_error") != self.seed_error:
            self.seed_error = meta.get("seed_error")
            say(f"SEED_ERROR {self.seed_error}" if self.seed_error else "SEED_OK")
        for message in set(meta.get("warnings") or []) - set(self.warned):
            say(f"WARNING {message}")
        self.warned = meta.get("warnings") or []

    def take(self, name: str, data: dict[str, Any]) -> None:
        if name in ("snapshot", "generation"):
            self.read(name, data)
        elif name == "ledger" and "from" not in data:
            self.show(patch.apply(self.state, data["patch"]))
        elif name in ("open", "ledger") and self.behind(data.get("rev")):
            for found, stored, _ in polled(self.args.slug):
                self.read(found, stored)

    def behind(self, rev: int | None) -> bool:
        return self.state is None or rev is None or rev > self.state["_meta"]["rev"]


def line(event, rules=""):
    where = f" on {event['target']}" if event.get("target") and " " in event["kind"] else f" {event.get('target', '')}"
    head = f"{event['by'].upper() if event['by'] == 'operator' else event['by']} rev={event['rev']} {event['kind']}{where.rstrip()}"
    if "id" in event:
        head += f" [{event['id']}]"
    if "note_text" in event:
        head += f" | Note: {json.dumps(event['note_text'], ensure_ascii=False)}"
    images = ""
    if event.get("image_paths"):
        images = (
            f" | Screenshots: {json.dumps(event['image_paths'], ensure_ascii=False)}."
            " Open each image: Claude use Read; Codex use view_image with the absolute path."
        )
    if "diff" in event:
        return f"{head} diff: {json.dumps(event['diff'], ensure_ascii=False)}{images}"
    if "text" in event:
        sep = " was:" if event["kind"].endswith("deleted") else ":"
        wrapped = (
            f" | REPLY RULES: {rules}"
            if rules and event.get("target") == "chat" and event["kind"].endswith("added")
            else ""
        )
        return f"{head}{sep} {json.dumps(event['text'], ensure_ascii=False)}{images}{wrapped}"
    return head + images


def alive(beat):
    if beat:
        beat.parent.mkdir(parents=True, exist_ok=True)
        beat.touch()


def backoff(delay: float, interval: float) -> float:
    """The wait after one more failed read of the ledger database: twice the last, at most BACKOFF_CAP_S, or
    --interval itself when that is longer than the cap."""
    return min(delay * 2, max(BACKOFF_CAP_S, interval))


def warned(exc: Exception, failure: str | None) -> str:
    """Print the stream warning for exc unless it repeats the last failure; the failure now on record."""
    if str(exc) != failure:
        say(f"WARNING ledger stream: {exc}")
    return str(exc)


def refusal(exc: Exception) -> str | None:
    """Why exc is a refusal that no reconnect clears, or None: an HTTP 401, or a 403 or 404 whose ledger error code
    names a refused credential or a missing ledger, never a proxy page or another resource's error."""
    if not isinstance(exc, urllib.error.HTTPError) or exc.code not in REFUSALS:
        return None
    try:
        error = json.loads(exc.read())["error"]
        code, message = error.get("code"), error.get("message")
    except (ValueError, KeyError, TypeError, AttributeError):
        code, message = None, None
    if REFUSALS[exc.code] not in (None, code):
        return None
    return f"HTTP {exc.code} {message or exc.reason}"


def refused(exc: Exception, again: bool) -> bool:
    """Whether exc is a refusal; one that follows a refusal, on a credential read again, prints STOPPED and exits 1,
    since another reconnect cannot clear it."""
    cause = refusal(exc)
    if cause and again:
        say(f"STOPPED ledger watch: {cause}")
        sys.exit(1)
    return cause is not None


def found(repository: Any, slug: str, interval: float) -> bool:
    """Whether the ledger exists, asked again after a growing wait while its database is unreachable."""
    delay, failure = interval, None
    while True:
        try:
            return repository.exists(slug)
        except sqlite3.DatabaseError as exc:
            failure = warned(exc, failure)
            time.sleep(delay)
            delay = backoff(delay, interval)


def session() -> int:
    """The process of the session running this watch: its nearest ancestor that is not a shell, or its parent once the
    session is gone and init or a subreaper adopted the shell or the watch."""
    from scripts.swarm_ledger import ports

    return ports.hooks().account_sessions.agent_pid()


def born(pid: int) -> str | None:
    """The start time of process pid, field 22 of its stat: empty once pid is gone, None when its stat cannot be
    read."""
    try:
        return (PROC / str(pid) / "stat").read_bytes().rsplit(b")", 1)[1].split()[19].decode()
    except FileNotFoundError:
        return ""
    except OSError:
        return None


def orphaned(parent: int, starter: int, start: str | None) -> None:
    """Exit 0 once the session that started the watch is gone: the watch's parent changed, or the session ended or a
    later process took its pid. A session whose stat cannot be read counts as running. A STOPPED line nobody reads any
    more is dropped, and stdout then points at the null device so the exit flush cannot fail."""
    now = born(starter)
    if os.getppid() == parent and (None in (start, now) or now == start):
        return
    try:
        say(f"STOPPED ledger watch: the session {starter} that started it is gone")
    except OSError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    sys.exit(0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("slug")
    parser.add_argument("--interval", type=float, default=3.0)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--as", dest="name")
    parser.add_argument("--since-rev", type=int)
    args = parser.parse_args()
    starter = session()
    origin = os.getppid(), starter, born(starter)
    from scripts.swarm_ledger import storage

    repository = storage.default()

    if not found(repository, args.slug, args.interval):
        sys.exit(f"no ledger {args.slug} in {core.LEDGER_DIR}")
    beat = core.watch_path(args.slug, args.name) if args.name else None
    watch = Watch(args, f"ledger {args.slug}", seen.marks_for(args.slug) if args.name else None)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
        sys.exit(0)

    if beat:
        atexit.register(beat.unlink, missing_ok=True)
        signal.signal(signal.SIGTERM, stop)
    headers, cursor, failure, delay, refused_once = None, None, None, args.interval, False
    while not stopping:
        orphaned(*origin)
        alive(beat)
        pause = args.interval
        try:
            headers = headers or credentials(args.slug)
            if stopping:
                continue
            for name, data, event_id in stream(args.slug, cursor, headers):
                orphaned(*origin)
                alive(beat)
                watch.take(name, data)
                cursor, failure, delay, refused_once = event_id or cursor, None, args.interval, False
        except Expired:
            cursor = None
            continue
        except storage.Missing:
            say(f"STOPPED ledger watch: no ledger {args.slug}")
            sys.exit(1)
        except (KeyError, TypeError):
            cursor = None
        except sqlite3.DatabaseError as exc:
            failure, pause, delay = warned(exc, failure), delay, backoff(delay, args.interval)
        except (OSError, ValueError) as exc:
            headers, refused_once = None, refused(exc, refused_once)
            failure = warned(exc, failure)
        time.sleep(pause)


if __name__ == "__main__":
    main()
