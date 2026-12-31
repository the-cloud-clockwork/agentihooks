"""The task completion round of a quick swarm: a reviewer session looks whether each listed task is really finished, and
code pokes the master through the room, holds a task that has not moved by the next round and keeps list, report and
log in the quick folder, so a handoff of the master changes nothing."""

import fcntl
import json
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from subprocess import DEVNULL, Popen
from typing import Any

from scripts import owned_launches
from scripts.quick import paths, registry, room
from scripts.quick.layout import MASTER
from scripts.swarm import limits

Row = dict[str, Any]
Judge = Callable[[registry.Swarm, str, list[Row]], list[Row] | None]

EVERY_S = 1800
SLACK_S = 60
SENDER = "completion-check"
UNFINISHED = ("not done", "half done")
NOT_CHECKED = "not checked"
OPEN = (*UNFINISHED, NOT_CHECKED)
NOTHING = "no task pending"
NO_SWARM = "no quick swarm"
RUNNING = "already running"
FAILED = "the reviewer failed"
REPORT = "report.json"
EMPTY = (
    "Task completion check: the list of what this quick swarm works on is empty, so nobody checks it. Write one line "
    "per task into {path}: a task in plain words, an issue, or a Google Doc link with its heading. Take a line out when "
    "it is finished. Every 30 minutes a session other than yours looks whether each task is really finished."
)
BROKEN = (
    "Task completion check: the reviewer could not run or gave no usable answer. It is tried again in 30 minutes; its "
    "last run is in {path}."
)
HEAD = "Task completion check: a session other than yours looked for proof. Not finished:"
TAIL = "Put somebody on each one. The list is {path}."
HELD = (
    "A HELD task has not moved since the last check, so you start no other builder until somebody is on it: hand it to "
    'an engineer with `agentihooks quick send <seat> "<id> <what to do>"`, or start a sub agent with expert in its '
    "name. When a task does not belong here, take its line out of the list and end the hold with "
    '`agentihooks seat limits drop <id> "<reason>" --slug {folder}`; while the line stands the next round holds it again.'
)


def _report(folder: Path) -> list[Row]:
    rows: list[Row] = paths.read_object(paths.completion(folder) / REPORT).get("tasks", [])
    return rows


def _name(row: Row) -> str:
    return " ".join(str(row["task"]).split()).casefold()


def _unmoved(row: Row, before: Row | None) -> bool:
    """Whether an unfinished task stands where the last round found it, with nobody on it."""
    if before is None or row["state"] not in UNFINISHED or row["state"] != before["state"]:
        return False
    return not row["moved"] and str(row["who"]).strip().casefold() in ("", "nobody")


def _hold(folder: Path, task: str, held: str, now: datetime) -> str:
    """The id of the task's hold: the open one, or a new one when an expert was put on the old one in vain."""
    slug = str(folder)
    current = next((limit for limit in limits.opened(slug) if limit.id == held), None)
    if current and not current.expert:
        return held
    if current:
        limits.drop(slug, held, "held again: it still has not moved")
    return limits.hold(slug, f"Completion check: {task}", now, now).id


def _release(folder: Path, held: str) -> None:
    if any(limit.id == held for limit in limits.opened(str(folder))):
        limits.drop(str(folder), held, "it moved, has somebody on it, is finished or left the list")


def _line(row: Row) -> str:
    missing = str(row["missing"]).rstrip(".")
    text = f"- {row['task']}: {row['state']}. Missing: {missing}. On it: {row['who'] or 'nobody'}."
    return f"{text} HELD as {row['held']}." if row["held"] else text


def _settle(folder: Path, rows: list[Row], now: datetime) -> list[Row]:
    """Compare a round with the last report, set and end the holds, save the report; the rows the master must read."""
    before = {_name(row): row for row in _report(folder)}
    kept: list[Row] = []
    told: list[Row] = []
    for row in rows:
        old = before.pop(_name(row), None)
        if old and row["state"] == NOT_CHECKED:
            kept.append(old)
            continue
        held = str(old["held"]) if old else ""
        if _unmoved(row, old):
            held = _hold(folder, row["task"], held, now)
        else:
            _release(folder, held)
            held = ""
        kept.append({**row, "held": held})
        if row["state"] in OPEN:
            told.append(kept[-1])
    for gone in before.values():
        _release(folder, str(gone["held"]))
    (paths.completion(folder) / REPORT).write_text(json.dumps({"tasks": kept}, indent=2))
    return told


def _post(folder: Path, text: str, now: datetime) -> None:
    room.post(folder, SENDER, MASTER, text, int(now.timestamp()))


def _once(folder: Path, name: str, text: str, now: datetime) -> None:
    marker = paths.completion(folder) / name
    if not marker.exists():
        marker.touch()
        _post(folder, text, now)


def _poke(folder: Path, told: list[Row]) -> str:
    held = [HELD.format(folder=folder)] if any(row["held"] for row in told) else []
    return "\n".join((HEAD, *map(_line, told), *held, TAIL.format(path=paths.task_list(folder))))


def _round(folder: Path, judge: Judge, now: datetime) -> str:
    swarm = registry.load(folder)
    if swarm is None:
        return NO_SWARM
    home = paths.completion(folder)
    listed = paths.read_text(paths.task_list(folder)).strip()
    if not listed:
        _settle(folder, [], now)
        _once(folder, "empty.told", EMPTY.format(path=paths.task_list(folder)), now)
        return NOTHING
    rows = judge(swarm, listed, _report(folder))
    if registry.load(folder) is None:
        return NO_SWARM
    if rows is None:
        _once(folder, "failed.told", BROKEN.format(path=home / "run"), now)
        return FAILED
    (home / "failed.told").unlink(missing_ok=True)
    told = _settle(folder, rows, now)
    if told:
        _post(folder, _poke(folder, told), now)
    report = _report(folder)
    unfinished = sum(row["state"] in OPEN for row in report)
    return f"{unfinished} of {len(report)} tasks not finished" if unfinished else NOTHING


def review(folder: Path, judge: Judge, now: datetime) -> str:
    """One whole round, never two at a time on one folder; its outcome, which is also its line in the log."""
    if registry.load(folder) is None:
        return NO_SWARM
    paths.create_completion(folder)
    home = paths.completion(folder)
    with (home / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return RUNNING
        outcome = _round(folder, judge, now)
        with (home / "log.md").open("a") as log:
            log.write(f"{now.astimezone(UTC):%Y-%m-%d %H:%M} UTC: {outcome}\n")
    return outcome


def start(folder: Path, environ: Mapping[str, str], now: float) -> str:
    """Start a round in a process of its own when the last one began 30 minutes ago; it works from the quick folder,
    away from the project settings of the master's repository, which may be gone."""
    paths.create_completion(folder)
    stamp = paths.completion(folder) / "started.at"
    if now - float(paths.read_text(stamp) or 0) < EVERY_S - SLACK_S:
        return "waiting"
    stamp.write_text(str(now))
    owned_launches.job(
        lambda: Popen(
            [sys.executable, "-m", "scripts.quick.cli", "review", "--folder", str(folder)],
            cwd=folder,
            env=dict(environ),
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
            start_new_session=True,
        )
    )
    return "started"
