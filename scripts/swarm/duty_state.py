"""agentihooks duty-state: what the resource check and the task completion check of a swarm's master seat keep between
rounds, held in the swarm store, so a slave on any computer goes on where the last one stopped.

While the store holds none of a text, the file this computer once kept it in is read, and what it says is brought over
at the first command; from then on nothing reads the file. An empty file counts as none, so a computer that never had
the state hides nothing.
"""

import argparse
import json
import os
import socket
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from scripts.events.bus import StateConflict
from scripts.events.redis_state import AtomicStateStore
from scripts.swarm import store as swarm_store
from scripts.swarm.store import RedisStore, SwarmError

BUCKET = "duties"
CLAIMS = "claims"
CLAIM_S = 30 * 60
KEPT_CHARS = 128 * 1024
WRITE_TRIES = 16
FILES = {
    "list": Path("completion", "list.md"),
    "report": Path("completion", "report.md"),
    "log": Path("completion", "log.md"),
    "readings": Path("master", "resource-check.log"),
}
GROWING = ("log", "readings")
TAKES = {"read": tuple(FILES), "write": ("report",), "append": ("list", *GROWING), "remove": ("list",)}


class Claim(TypedDict):
    by: str
    at: float


def _states(store: RedisStore, slug: str) -> AtomicStateStore:
    return AtomicStateStore(store.redis, BUCKET, prefix=store.key(slug))


def _file(slug: str, what: str, home: Path) -> str:
    if what not in FILES:
        return ""
    try:
        text = (home / ".agentihooks" / "swarm" / slug / FILES[what]).read_text(errors="replace")
    except OSError:
        return ""
    return text if text.strip() else ""


def _newest(what: str, text: str) -> str:
    """The text, or of one that only grows its last whole lines within KEPT_CHARS."""
    if what not in GROWING or len(text) <= KEPT_CHARS:
        return text
    return text[-KEPT_CHARS - 1 :].partition("\n")[2] or text[-KEPT_CHARS:]


def change(store: RedisStore, slug: str, what: str, home: Path, edit: Callable[[str], str]) -> str:
    """Edit one text in a step no other computer can come between, and return it as kept. The file's text is written
    even when the edit changes nothing; with neither, an edit that changes nothing writes nothing."""
    states = _states(store, slug)
    for _ in range(WRITE_TRIES):
        entry = states.get(what)
        before = _file(slug, what, home) if entry is None else entry.value.decode()
        after = _newest(what, edit(before))
        if after == before and (entry is not None or not before):
            return after
        try:
            if entry is None:
                states.create(what, after.encode())
            else:
                states.update(what, after.encode(), entry.revision)
            return after
        except StateConflict:
            continue
    raise StateConflict(f"the {what} of the duties of {slug} kept changing")


def read(store: RedisStore, slug: str, what: str, home: Path) -> str:
    return change(store, slug, what, home, lambda text: text)


def bring(store: RedisStore, slug: str, home: Path) -> bool:
    """Bring this computer's files over where the store holds none, and tell whether the swarm has resource readings."""
    for what in FILES:
        read(store, slug, what, home)
    return _states(store, slug).get("readings") is not None


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _listed(text: str, given: str) -> str:
    kept = text if not text or text.endswith("\n") else f"{text}\n"
    known = _lines(text)
    return kept + "".join(f"{line}\n" for line in dict.fromkeys(_lines(given)) if line not in known)


def _unlisted(text: str, given: str) -> str:
    gone = _lines(given)
    return "".join(line for line in text.splitlines(keepends=True) if line.strip() not in gone)


def claim(store: RedisStore, slug: str, name: str, home: Path, by: str, now: float) -> bool:
    """Take the name for CLAIM_S seconds, unless another holder took it less than that ago; its own holder takes it
    anew."""

    def edit(text: str) -> str:
        held: dict[str, Claim] = json.loads(text or "{}")
        fresh = {key: one for key, one in held.items() if now - one["at"] < CLAIM_S}
        if name not in fresh or fresh[name]["by"] == by:
            fresh[name] = Claim(by=by, at=now)
        return json.dumps(fresh)

    return json.loads(change(store, slug, CLAIMS, home, edit))[name]["by"] == by


def release(store: RedisStore, slug: str, name: str, home: Path, by: str) -> None:
    def edit(text: str) -> str:
        held: dict[str, Claim] = json.loads(text or "{}")
        return json.dumps({key: one for key, one in held.items() if (key, one["by"]) != (name, by)})

    change(store, slug, CLAIMS, home, edit)


def _edit(action: str, what: str, given: str, by: str, now: float) -> Callable[[str], str]:
    if action == "write":
        return lambda _: given
    if action == "remove":
        return lambda text: _unlisted(text, given)
    if what == "list":
        return lambda text: _listed(text, given)
    stamp = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M UTC")
    return lambda text: f"{text.rstrip()}\n{stamp} {by}: {given.strip()}\n".lstrip()


def _run(action: str, slug: str, what: str, given: str) -> int:
    home, now, host = Path.home(), time.time(), socket.gethostname()
    name = os.environ.get("AGENTIHOOKS_AGENT_NAME")
    if action == "claim" and not name:
        raise SwarmError("a session with no agent name cannot be told from another one, so it claims nothing")
    by = f"{name or 'a session'} on {host}"
    store = swarm_store.connect()  # pyright: ignore[reportUnknownMemberType]
    store.config(slug)
    if action == "claim":
        taken = claim(store, slug, what, home, by, now)
        print("claimed" if taken else "refused")
        return 0 if taken else 1
    if action == "release":
        release(store, slug, what, home, by)
    elif action == "read":
        sys.stdout.write(read(store, slug, what, home))
    else:
        change(store, slug, what, home, _edit(action, what, given, by, now))
    return 0


def main(argv: list[str]) -> int:
    """Run one action on the duty state of a swarm; write, append and remove take their text on standard input. Exits 1
    when a claim is refused and 2 when nothing was read or saved."""
    parser = argparse.ArgumentParser(prog="agentihooks duty-state")
    parser.add_argument("action", choices=(*TAKES, "claim", "release"))
    parser.add_argument("slug")
    parser.add_argument("what", help="list, report, log or readings; for claim and release the name of what is claimed")
    args = parser.parse_args(argv)
    if args.what not in TAKES.get(args.action, (args.what,)):
        parser.error(f"{args.action} takes {', '.join(TAKES[args.action])}, not {args.what!r}")
    given = sys.stdin.read() if args.action in ("write", "append", "remove") else ""
    if args.action in ("write", "append", "remove") and not given.strip():
        print("duty-state: no text on standard input, nothing was saved", file=sys.stderr)
        return 2
    try:
        return _run(args.action, args.slug, args.what, given)
    except (SwarmError, StateConflict, *swarm_store.store_errors()) as exc:
        print(f"duty-state: {exc}", file=sys.stderr)
        return 2
