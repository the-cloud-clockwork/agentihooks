"""What happened to each master claude ai login: its logins, token refreshes, restored copies and refused checks.

A machine writes a row beside the slot when the event happens, with no network, so a launch neither waits for the history
nor fails on it. The keeper of a hive then carries the new rows into one OpenBao record for each slot, apart from the
record of the login itself, so the list of any machine names the events of all of them. A row holds a time, names and
end dates, never a key of the login, a part of one or a digest of one.
"""

import fcntl
import json
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, TypedDict, cast, get_args

from scripts import openbao_kv
from scripts.aicode_tokens import atomic_write

FILENAME = "history.json"
LOCK = "history.lock"
RECORD = "agentihooks/master-claude-login-history-{number}"
ROWS = "rows"
KEPT = 100
CHECK = "launch check"
KEY = "renewal key"
DATE = "%Y-%m-%d %H:%M UTC"
NOT_KEPT = "master login history not kept: {error}"
NOT_SHARED = "master login history not shared: {error}"
NOT_READ = "master login history of the other machines not read: {error}"

Event = Literal["login", "refresh", "restored", "refused"]


class Row(TypedDict):
    """One event. ``why`` says what was refused, ``sign_in_ends`` and ``access_ends`` are the end dates the login
    carried then, in epoch milliseconds, 0 where it carried none."""

    at: float
    machine: str
    event: Event
    why: str
    account: str
    sign_in_ends: int
    access_ends: int


class Kept(TypedDict):
    """The rows of this machine and the time of the last one the shared record took."""

    rows: list[Row]
    shared: float


def _merged(*parts: Sequence[Row]) -> list[Row]:
    """The rows of all ``parts`` once each in the order of their times, the newest ``KEPT`` of each event, so repeated
    refusals never push out the refresh that explains them."""
    once = {json.dumps(row, sort_keys=True): row for part in parts for row in part}
    ordered = sorted(once.values(), key=lambda row: row["at"])
    kept = [row for event in get_args(Event) for row in [row for row in ordered if row["event"] == event][-KEPT:]]
    return sorted(kept, key=lambda row: row["at"])


def _load(folder: Path) -> Kept:
    try:
        return cast(Kept, json.loads((folder / FILENAME).read_bytes()))
    except (OSError, ValueError):
        return Kept(rows=[], shared=-1.0)


def _save(folder: Path, kept: Kept) -> None:
    atomic_write(folder / FILENAME, json.dumps(kept).encode(), 0o600)


@contextmanager
def _locked(folder: Path) -> Iterator[None]:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def add(folder: Path, row: Row) -> None:
    """Keep ``row`` beside the slot in ``folder``. A file that cannot be written is said and stops nothing."""
    try:
        with _locked(folder):
            kept = _load(folder)
            _save(folder, Kept(rows=_merged(kept["rows"], [row]), shared=kept["shared"]))
    except OSError as exc:
        print(NOT_KEPT.format(error=exc), file=sys.stderr)


def _shared(record: Mapping[str, str]) -> list[Row]:
    return cast("list[Row]", json.loads(record.get(ROWS) or "[]"))


def share(bao: openbao_kv.OpenBao, folder: Path, number: int) -> None:
    """Carry the rows the shared record of slot ``number`` lacks into it. The lock is not held meanwhile, so no launch
    waits for the store, and rows a failed write left here go with the next pass."""
    new = [row for row in (kept := _load(folder))["rows"] if row["at"] > kept["shared"]]
    if not new:
        return
    try:
        openbao_kv.update(
            bao, RECORD.format(number=number), lambda current: {ROWS: json.dumps(_merged(_shared(current), new))}
        )
        with _locked(folder):
            _save(folder, Kept(rows=_load(folder)["rows"], shared=new[-1]["at"]))
    except (OSError, ValueError, openbao_kv.OpenBaoError) as exc:
        print(NOT_SHARED.format(error=exc), file=sys.stderr)


def rows(folder: Path, bao: openbao_kv.OpenBao | None = None, number: int = 1) -> list[Row]:
    """The events of slot ``number`` in the order of their times: those of every machine where the store answers, and
    always those of this one."""
    others: list[Row] = []
    if bao is not None:
        try:
            others = _shared(openbao_kv.read(bao, RECORD.format(number=number))[0])
        except (ValueError, openbao_kv.OpenBaoError) as exc:
            print(NOT_READ.format(error=exc), file=sys.stderr)
    return _merged(others, _load(folder)["rows"])


def _date(milliseconds: int) -> str:
    return time.strftime(DATE, time.gmtime(milliseconds / 1000)) if milliseconds else "unknown"


def words(row: Row) -> str:
    """One row as the list prints it."""
    why = f", {row['why']}" if row["why"] else ""
    return (
        f"  {time.strftime(DATE, time.gmtime(row['at']))} {row['event']} on {row['machine']}{why}, "
        f"{row['account'] or 'unknown'}, access ends {_date(row['access_ends'])}, "
        f"sign in ends {_date(row['sign_in_ends'])}"
    )
