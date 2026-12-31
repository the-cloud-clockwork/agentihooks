import fcntl
import json
import os
import tempfile
from collections.abc import Callable, Generator, Sequence
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

from scripts import master_claude_login as login
from scripts import master_login_history
from scripts.hive import hive_state
from scripts.scheduler import lease
from scripts.swarm import naming
from scripts.swarm import store as swarm_store

RENEWAL = "login-renewal"
ELSEWHERE = "another machine or process signs a login in; one renewal runs at a time"
NO_RECORDS = "the shared records that allow one renewal at a time do not answer: {error}"


class Attempt(TypedDict):
    identity: str
    account: str
    at: float
    completed: float
    readers: list[str]
    blocked: bool


class State(TypedDict):
    attempts: dict[str, Attempt]
    notices: list[str]


def _shared(number: int, change: Callable[[Attempt | None], Attempt] | None = None) -> Attempt | None:
    account = login.logins().get(number)
    if not account:
        return None
    store = hive_state.records(swarm_store.connect(os.environ).redis, "login-clock")
    key = f"login-clock-attempt-{account}"
    return cast(Attempt | None, hive_state.read(store, key) if change is None else hive_state.amend(store, key, change))


@contextmanager
def alone() -> Generator[None]:
    """Hold the one renewal all machines share; refused while another process holds it or the records do not answer."""
    with ExitStack() as held:
        try:
            store = hive_state.records(swarm_store.connect(os.environ).redis, "login-clock")
            held.enter_context(lease.dispatch_lock(store, RENEWAL))
        except lease.Busy:
            raise login.LoginRefused(ELSEWHERE) from None
        except Exception as exc:
            raise login.LoginRefused(NO_RECORDS.format(error=type(exc).__name__)) from exc
        yield


@contextmanager
def _locked() -> Generator[tuple[Path, State]]:
    home = Path(login.hooks_config.AGENTIHOOKS_HOME)
    home.mkdir(parents=True, exist_ok=True)
    path = home / "login-clock-state.json"
    with (home / "login-clock-state.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = cast(State, json.loads(path.read_text())) if path.exists() else State(attempts={}, notices=[])
        yield path, state


def _save(path: Path, state: State) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    staged = Path(name)
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(state, stream)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def begin(number: int, readers: Sequence[str], at: float) -> None:
    with _locked() as (path, state):
        state["attempts"][str(number)] = Attempt(
            identity=uuid4().hex,
            account=login.logins()[number],
            at=at,
            completed=0,
            readers=list(readers),
            blocked=True,
        )
        _save(path, state)
        attempt = state["attempts"][str(number)]

        def start(previous: Attempt | None) -> Attempt:
            if previous and previous["blocked"]:
                raise PermissionError("a master must clear the stopped clock attempt on another machine")
            return attempt

        _shared(number, start)


def completed(number: int, at: float) -> None:
    with _locked() as (path, state):
        attempt = state["attempts"][str(number)]
        attempt["completed"], attempt["blocked"] = at, False

        def finish(previous: Attempt | None) -> Attempt:
            if previous is None or previous["identity"] != attempt["identity"]:
                raise PermissionError("the clock attempt changed on another machine")
            return attempt

        _shared(number, finish)
        _save(path, state)


def blocked(number: int) -> bool:
    try:
        shared = _shared(number)
    except Exception:
        return True
    if shared is not None:
        return shared["blocked"]
    with _locked() as (_, state):
        attempt = state["attempts"].get(str(number))
        return bool(attempt and attempt["account"] == login.logins().get(number) and attempt["blocked"])


def clear(number: int, actor: str) -> None:
    if actor != "master" and (not actor.startswith("master@") or not naming.master_lane(actor)):
        raise PermissionError("a master must clear a stopped clock attempt")
    shared = _shared(number)
    if shared is not None:
        _shared(number, lambda previous: {**cast(Attempt, previous), "blocked": False})
    with _locked() as (path, state):
        if attempt := state["attempts"].get(str(number)):
            attempt["blocked"] = False
            _save(path, state)


def refused_since(number: int, at: float) -> bool:
    return any(
        row["event"] == "refused" and row["at"] >= at for row in master_login_history.rows(login.root(number), number)
    )


def _answered(reader: str, after: float) -> bool:
    if not reader:
        return False
    try:
        with Path(reader).open() as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if row.get("type") != "assistant" or row.get("isApiErrorMessage"):
                        continue
                    at = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
                    if at > after and row.get("message", {}).get("role") == "assistant":
                        return True
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        return False
    return False


def proven() -> bool:
    with _locked() as (_, state):
        attempts = dict(state["attempts"])
    named = login.logins()
    return any(
        attempt["account"] == named.get(int(number))
        and attempt["completed"] > 0
        and not attempt["blocked"]
        and bool(attempt["readers"])
        and all(_answered(reader, attempt["completed"]) for reader in attempt["readers"])
        and not refused_since(int(number), attempt["at"])
        for number, attempt in attempts.items()
    )


def told(key: str) -> bool:
    with _locked() as (_, state):
        return key in state["notices"]


def tell(key: str) -> None:
    with _locked() as (path, state):
        if key not in state["notices"]:
            state["notices"].append(key)
            _save(path, state)
