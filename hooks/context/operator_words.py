"""The operator's own words in an append only log, indexed by normalized line hashes.

A relay to the ledger is accepted only when it quotes words recorded here for a master or planner of its swarm.
Swarm entries are mirrored into the shared swarm key value store, where a hosted ledger server reads them. So is what
he typed himself in a named session with no swarm: there it tells readers his words and backs no quote.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from fnmatch import fnmatchcase
from typing import Any

from hooks.common import log
from hooks.context import master_coding, pane_texts, scheduled_prompts
from hooks.context.swarm_heartbeat import is_operator_prompt
from scripts.aicode_tokens import atomic_write
from scripts.swarm import typed_time

TTL_SEC = 3600
KEPT = 50
KEPT_OUTSIDE = 1000
BUCKET = "operator-words"
NAMES_KEY = "names"
AMEND_TRIES = 8
BEFORE_S, KEEP_S = 60.0, 5.0
_SHARED = []
_REFUSED: list[str] = []


def _dir():
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "operator_words"


def _path(name):
    return _dir() / (re.sub(r"[^A-Za-z0-9_.@-]", "_", name) + ".json")


def _norm(text):
    return " ".join(str(text).lower().split())


def _unmark_lost(connection: sqlite3.Connection) -> None:
    """Once per file: a session with no bus settings marked its rows as sent though the shared store never got them."""
    if connection.execute("PRAGMA user_version").fetchone()[0]:
        return
    with connection:
        connection.execute("DELETE FROM stored WHERE entry IN (SELECT entry FROM outside)")
        connection.execute("PRAGMA user_version = 1")


@contextmanager
def _store(migrate: bool = True) -> Iterator[sqlite3.Connection]:
    path = _dir() / "words.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            "CREATE TABLE IF NOT EXISTS entries ("
            "id INTEGER PRIMARY KEY, swarm TEXT NOT NULL, name TEXT NOT NULL, "
            "at REAL NOT NULL, words TEXT NOT NULL, norm TEXT NOT NULL);"
            "CREATE INDEX IF NOT EXISTS entry_swarm ON entries(swarm);"
            "CREATE INDEX IF NOT EXISTS entry_name ON entries(name);"
            "CREATE TABLE IF NOT EXISTS lines ("
            "name TEXT NOT NULL, hash TEXT NOT NULL, entry INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE);"
            "CREATE INDEX IF NOT EXISTS line_hash ON lines(name, hash);"
            "CREATE TABLE IF NOT EXISTS legacy (name TEXT PRIMARY KEY);"
            "CREATE TABLE IF NOT EXISTS stored ("
            "entry INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE);"
            "CREATE TABLE IF NOT EXISTS outside ("
            "entry INTEGER PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE);"
        )
        _unmark_lost(connection)
        if migrate:
            _migrate(connection)
        with connection:
            yield connection
        _publish_pending(connection)
    finally:
        connection.close()


def _hash(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


def _append(connection: sqlite3.Connection, swarm: str, name: str, at: float, words: str) -> int | None:
    entry = connection.execute(
        "INSERT INTO entries (swarm, name, at, words, norm) VALUES (?, ?, ?, ?, ?)",
        (swarm, name, at, words, _norm(words)),
    ).lastrowid
    connection.executemany(
        "INSERT INTO lines (name, hash, entry) VALUES (?, ?, ?)",
        [(name, _hash(_norm(line)), entry) for line in words.splitlines()],
    )
    return entry


def _refused(error: Exception) -> None:
    if not _REFUSED:
        _REFUSED.append(str(error))
        logging.getLogger(__name__).warning("the bus refused the shared operator words store: %s", error)


def _settings() -> Mapping[str, str] | None:
    """What the shared store is opened with. A session outside a swarm has no bus settings and takes the saved ones of
    the root hive; None without any, since a bus with no settings lives in this process's memory and loses his words."""
    from scripts.events import state
    from scripts.events.config import BACKEND_ENV, store_environ
    from scripts.storage.errors import StoreError

    if state.backend(bucket=BUCKET) != "bus" or os.environ.get(BACKEND_ENV):
        return os.environ
    try:
        saved = store_environ()
    except StoreError:
        return None
    return saved if saved.get(BACKEND_ENV) == "nats" else None


def _shared() -> Any:
    from scripts.events import state
    from scripts.events.bus import StateRefused

    if not _SHARED:
        errors = state.unavailable()
        settings = _settings()
        if settings is None:
            return None
        try:
            _SHARED.append(state.open_state(BUCKET, settings))
        except StateRefused as refused:
            _refused(refused)
            return None
        except errors:
            return None
    return _SHARED[0]


def _shared_call(action, default):
    from scripts.events import state
    from scripts.events.bus import StateRefused

    shared = _shared()
    if shared is None:
        return default
    try:
        return action(shared)
    except StateRefused as refused:
        _refused(refused)
        return default
    except state.unavailable():
        return default


def _writes_shared() -> bool:
    """Whether this process may write the shared store; a bus credential that grants no operator words write skips it."""
    from scripts.events import state

    if state.backend(bucket=BUCKET) != "bus":
        return True
    from scripts.events.config import BusConfig

    try:
        from scripts.events.nats import publishes
    except ModuleNotFoundError:
        return False
    return publishes(BusConfig.from_environ(_settings() or os.environ).credentials, f"$KV.{BUCKET}.{NAMES_KEY}")


def _rows_key(name):
    return "name." + hashlib.sha256(name.encode()).hexdigest()


def _read(shared, key):
    entry = shared.get(key)
    return [] if entry is None else json.loads(entry.value)


def _amend(shared, key, change):
    from scripts.events.bus import StateConflict

    for attempt in range(AMEND_TRIES):
        entry = shared.get(key)
        value = json.dumps(change([] if entry is None else json.loads(entry.value))).encode()
        try:
            if entry is None:
                shared.create(key, value)
            else:
                shared.update(key, value, entry.revision)
            return True
        except StateConflict as conflict:
            if attempt == AMEND_TRIES - 1:
                raise StateConflict(f"state key {key!r} kept changing") from conflict


def _newest_outside(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    outside = [row for row in rows if not row["swarm"]]
    dropped = outside[: max(0, len(outside) - KEPT_OUTSIDE)]
    return [row for row in rows if row not in dropped]


def _mirror(swarm: str, name: str, at: float, words: str) -> bool:
    from hooks.secrets import redact

    if not _writes_shared():
        return False
    row = {"swarm": swarm, "at": at, "words": redact(words, mode="strict")}

    def push(shared: Any) -> bool:
        _amend(shared, NAMES_KEY, lambda names: names if name in names else [*names, name])
        return _amend(shared, _rows_key(name), lambda rows: rows if row in rows else _newest_outside([*rows, row]))

    return _shared_call(push, False)


def _publish_pending(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        "SELECT id, swarm, name, at, words FROM entries WHERE (swarm != '' OR id IN (SELECT entry FROM outside)) "
        "AND id NOT IN (SELECT entry FROM stored) ORDER BY at, id"
    ).fetchall()
    published: list[tuple[int]] = []
    for entry, swarm, name, at, words in rows:
        if not _mirror(swarm, name, at, words):
            break
        published.append((entry,))
    with connection:
        connection.executemany("INSERT OR IGNORE INTO stored VALUES (?)", published)


def _shared_rows(name):
    rows = _shared_call(lambda shared: _read(shared, _rows_key(name)), [])
    return sorted(rows, key=lambda row: row["at"], reverse=True)


def _shared_match(name: str, needle: str, since: float | None) -> tuple[str] | None:
    owned = (row for row in _shared_rows(name) if row["swarm"])
    return _typed_match(((row["words"],) for row in owned if since is None or row["at"] > since), needle)


def _shared_forget(swarms: frozenset[str]) -> None:
    def drop(shared: Any) -> None:
        for name in _read(shared, NAMES_KEY):
            if any(row["swarm"] in swarms for row in _read(shared, _rows_key(name))):
                _amend(shared, _rows_key(name), lambda rows: [row for row in rows if row["swarm"] not in swarms])

    _shared_call(drop, None)


def _offline_swarm(name):
    from scripts.swarm.naming import legacy_slug, parse

    return None if parse(name) else legacy_slug(name)


def _legacy_swarms(paths):
    from scripts.swarm.naming import registered_slug
    from scripts.swarm.store import store_errors

    swarms = dict.fromkeys(paths)
    for path in paths:
        try:
            swarm = registered_slug(path.stem)
        except store_errors():
            break
        swarms[path] = _offline_swarm(path.stem) if swarm is None else swarm
    return swarms


def _migrate(connection):
    if connection.execute("SELECT 1 FROM legacy WHERE name = ''").fetchone():
        return
    swarms = _legacy_swarms([path for path in _dir().glob("*.json") if _load(path.stem)["rows"]])
    clean = {}
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for path, swarm in swarms.items():
            if swarm is None:
                continue
            data = _load(path.stem)
            clean[path.stem] = {"sessions": data["sessions"]}
            if connection.execute("INSERT OR IGNORE INTO legacy VALUES (?)", (path.name,)).rowcount:
                for row in data["rows"]:
                    _append(connection, swarm, path.stem, row["at"], row["words"])
    for name, data in clean.items():
        _save(name, data)
    if None not in swarms.values():
        with connection:
            connection.execute("INSERT OR IGNORE INTO legacy VALUES ('')")


def _typed_match(rows: Iterable[tuple[str]], needle: str) -> tuple[str] | None:
    """The first row in which he typed the words himself, in one stretch outside its pasted blocks."""
    from scripts.swarm.order_limits import typed_parts

    return next((row for row in rows if any(needle in _norm(part) for part in typed_parts(row[0]))), None)


def _line_match(connection: sqlite3.Connection, name: str, needle: str, since: float | None) -> tuple[str] | None:
    rows = connection.execute(
        "SELECT entries.words FROM lines JOIN entries ON entries.id = lines.entry "
        "WHERE lines.name = ? AND lines.hash = ? AND (? IS NULL OR entries.at > ?) "
        "ORDER BY entries.at DESC, entries.id DESC",
        (name, _hash(needle), since, since),
    )
    return _typed_match(rows, needle)


def forget(*swarms: str) -> None:
    with _store() as connection:
        connection.executemany("DELETE FROM entries WHERE swarm = ?", [(swarm,) for swarm in swarms])
    _shared_forget(frozenset(swarms))


def _load(name):
    try:
        data = json.loads(_path(name).read_text())
    except (OSError, ValueError):
        data = {}
    return {"sessions": data.get("sessions", []), "rows": data.get("rows", [])}


def recorded(pattern: str) -> list[str]:
    with _store() as connection:
        names = connection.execute("SELECT DISTINCT name FROM entries").fetchall()
    shared = set(_shared_call(lambda state: _read(state, NAMES_KEY), []))
    return sorted(name for name in {name for (name,) in names} | shared if fnmatchcase(name, pattern))


def since(name: str, at: float) -> list[str]:
    """What he typed to ``name`` on this machine from ``at`` on, oldest first. It only reads: it publishes nothing."""
    path = _dir() / "words.sqlite3"
    if not path.is_file():
        return []
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT words FROM entries WHERE name = ? AND at >= ? ORDER BY at, id", (name, at))
        return [words for (words,) in rows]
    finally:
        connection.close()


def waiting(slug: str, name: str, silent_since: float) -> list[str]:
    """What he sent ``name`` that a session silent since then never answered: his words from a minute before that, and
    his last ones when no turn after them ended before."""
    start = silent_since - BEFORE_S
    typed, answered = typed_time.last(slug, name), typed_time.answered(slug, name)
    if typed is not None and (answered is None or answered < typed or answered >= start * 1000):
        start = min(start, typed / 1000 - KEEP_S)
    return since(name, start)


def _save(name: str, data: Any) -> None:
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(data).encode(), 0o600)


def record(name: str, words: str, now: float | None = None, swarm: str = "", share: bool = False) -> bool:
    """Keep words for a name. The shared store takes those of a swarm, and with no swarm only those marked ``share``."""
    now = time.time() if now is None else now
    text = str(words or "").strip()
    if not (name and text):
        return False
    with _store(migrate=False) as connection:
        entry = _append(connection, swarm or "", name, now, text)
        if share:
            connection.execute("INSERT INTO outside VALUES (?)", (entry,))
    return True


def message(name: str, quote: str, now: float | None = None, within: float | None = TTL_SEC) -> str:
    """The whole kept message, its pasted blocks included, in which he typed the quote outside them."""
    needle = _norm(quote)
    if not needle:
        return ""
    now = time.time() if now is None else now
    since = None if within is None else now - within
    with _store() as connection:
        row = _line_match(connection, name, needle, since)
        if row is None:
            row = _typed_match(
                connection.execute(
                    "SELECT words FROM entries WHERE name = ? AND instr(norm, ?) > 0 "
                    "AND (? IS NULL OR at > ?) ORDER BY at DESC, id DESC",
                    (name, needle, since, since),
                ),
                needle,
            )
    row = row or _shared_match(name, needle, since)
    return row[0] if row else ""


def matching(name: str, quote: str, now: float | None = None, within: float | None = TTL_SEC) -> str:
    """What he typed in the kept message that holds the quote, without the blocks he pasted in it."""
    from scripts.swarm.order_limits import typed_only

    return typed_only(message(name, quote, now, within))


def _opening(name, session):
    """True once per session: the first prompt of a swarm agent is its launch or handoff prompt."""
    data = _load(name)
    if not session or session in data["sessions"]:
        return False
    data["sessions"] = (data["sessions"] + [session])[-KEPT:]
    _save(name, data)
    return True


def nobodys(prompt: str, name: str, session: str) -> bool:
    """Whether a prompt with no delivery mark is still not the operator's: one the session scheduled for itself, or
    the first of a session the swarm launched. It is asked before ``typed`` records the session."""
    if scheduled_prompts.fired(session, prompt):
        return True
    launched = bool(session) and not master_coding.seat(session)
    return launched and session not in _load(name)["sessions"]


def unsent(screen: str, slug: str) -> bool:
    """Whether text he wrote and has not sent stands in the input line of a styled screen; a faint suggestion, a choice
    and a text of the swarm are not his."""
    from scripts.swarm.pane import selection_prompt, typed_input

    return not selection_prompt(screen) and is_operator_prompt(typed_input(screen), slug)


def _speaker(env, session):
    seat = master_coding.seat(session)
    if seat:
        return seat.get("name"), seat.get("slug"), True
    return env.get("AGENTIHOOKS_AGENT_NAME"), env.get("AGENTIHOOKS_SWARM"), False


def _arguments() -> list[str]:
    """What the Claude process of this hook was started with; empty for another harness or an unreadable process."""
    from hooks.context import account_sessions
    from hooks.targets import DEFAULT_TARGET, current_target

    if current_target() != DEFAULT_TARGET:
        return []
    return account_sessions._cmdline(account_sessions.agent_pid(), account_sessions._PROC)  # pyright: ignore[reportPrivateUsage]


def _attended(env: Mapping[str, str], arguments: list[str]) -> bool:
    """Whether the operator types in this session: no headless run and no crew seat of a quick swarm."""
    from hooks.context import worker_mode
    from scripts.quick import layout, member

    if worker_mode.active(env) or not {"-p", "--print"}.isdisjoint(arguments[1:]):
        return False
    found = member.find(env)
    seat = env.get(member.SEAT_ENV) or (found.seat.seat if found else layout.MASTER)
    return seat == layout.MASTER


def _launched(arguments: list[str], name: str, session: str, prompt: str) -> bool:
    """Whether a session with no swarm was started with this prompt. Claude keeps it among its arguments; elsewhere the
    first prompt of a session counts as that one."""
    if arguments:
        given = arguments[arguments.index("--") + 1 :] if "--" in arguments else arguments
        return _norm(prompt) in map(_norm, given)
    return not session or _opening(name, session)


def _launch_opening(name: str, session: str, prompt: str) -> bool:
    from hooks.context import account_sessions

    try:
        arguments = _arguments()
        if "--" not in arguments:
            return False
        pid = account_sessions.agent_pid()
        started = (account_sessions._PROC / str(pid) / "stat").read_text().rpartition(")")[2].split()[19]
        opening = _opening(name, f"process:{session}:{pid}:{started}")
        return opening and arguments[arguments.index("--") + 1 :] == [prompt]
    except (OSError, ValueError, IndexError) as error:
        log("operator launch not identified", {"error": str(error)})
        return False


def _his_outside(env: Mapping[str, str], name: str, session: str = "", prompt: str | None = None) -> bool:
    """Whether he typed this prompt, or gave an answer when there is none, in a session with no swarm. A doubt keeps
    the words on this machine and never loses them."""
    try:
        arguments = _arguments()
        return _attended(env, arguments) and (prompt is None or not _launched(arguments, name, session, prompt))
    except (OSError, ValueError, LookupError, RuntimeError) as error:
        log("operator words not shared", {"name": name, "error": str(error)})
        return False


def heard_prompt(
    prompt: str, environ: Mapping[str, str] | None = None, now: float | None = None, session: str = ""
) -> bool:
    """Whether he typed the prompt; it is decided before his words are saved, so a failed save changes nothing."""
    from scripts.events.bus import StateConflict

    env = os.environ if environ is None else environ
    name, slug, seated = _speaker(env, session)
    if not name or not is_operator_prompt(prompt, slug):
        return False
    now = time.time() if now is None else now
    opening = slug and not seated and _opening(name, session)
    launched = slug and _launch_opening(name, session, prompt)
    if opening or launched:
        return False
    share = not slug and _his_outside(env, name, session, prompt)
    try:
        record(name, prompt, now, slug, share=share)
    except (sqlite3.Error, StateConflict, OSError, RuntimeError, ValueError, LookupError) as error:
        log("operator words not recorded", {"error": str(error)})
    return True


def cleared(session: str) -> None:
    """Count the launch prompt as seen in a session a clear started: its agent was launched before it."""
    name, slug, _ = _speaker(os.environ, session)
    if name and slug:
        _opening(name, session)


def _answer_words(payload):
    for source in (payload.get("tool_response"), payload.get("tool_input")):
        if isinstance(source, dict) and source.get("answers"):
            notes = [a.get("notes") for a in (source.get("annotations") or {}).values() if isinstance(a, dict)]
            return "\n".join(str(w) for w in [*source["answers"].values(), *notes] if w)
    return ""


def heard_answer(payload: dict[str, Any], environ: Mapping[str, str] | None = None, now: float | None = None) -> bool:
    if payload.get("tool_name") != "AskUserQuestion":
        return False
    env = os.environ if environ is None else environ
    name, slug, _ = _speaker(env, payload.get("session_id"))
    return record(name, _answer_words(payload), now, slug, share=not slug and _his_outside(env, name))


def heard(payload, environ=None, now=None):
    if "prompt" in payload:
        return heard_prompt(payload["prompt"], environ, now, payload.get("session_id"))
    return heard_answer(payload, environ, now)


def _his(payload: dict[str, Any], env: Any, now: float | None) -> bool:
    session = payload.get("session_id") or ""
    if scheduled_prompts.fired(session, payload.get("prompt")):
        name, slug, seated = _speaker(env, session)
        if pane_texts.spend(session, payload.get("prompt")) and name and slug and not seated:
            _opening(name, session)
        return False
    if env.get("AGENTIHOOKS_AGENT_NAME") or master_coding.seat(payload.get("session_id")):
        return heard(payload, env, now)
    return is_operator_prompt(payload.get("prompt", ""), env.get("AGENTIHOOKS_SWARM"))


def typed(payload: dict[str, Any], environ: Any = None, now: float | None = None) -> bool:
    """True when the payload holds the operator's own words: a named session records them, an unnamed one has no launch prompt.

    A prompt of his stays his when saving it fails. A prompt equal to one of the last KEPT the session scheduled with a
    cron or wakeup tool never counts. The time of his words is kept for the whole machine.
    """
    if not _his(payload, os.environ if environ is None else environ, now):
        return False
    try:
        typed_time.keep_any(int((time.time() if now is None else now) * 1000))
    except OSError as error:
        log("time the operator typed not kept", {"error": str(error)})
    return True
