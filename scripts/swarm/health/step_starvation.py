"""Tick step starvation: each step's last completed run, read from the pass records, and an alarm once a step that ran
has not completed within three of its windows.

A pass record row counts as a completed run when its outcome is ok, or late without being abandoned. A row resting on
its interval or a closed gate is not a run. A cut row is written when the lane ends, before its run does: that run
completes once its own timed row reads success, unless its step writes for the pass, which went on without it. Every
other row (abandoned, cut with no such end, held, failed or dropped) is a miss: the
first miss after a completed run starts the starvation clock and each miss counts one pass. A step whose clock passes
three windows, its interval from budgets.FLOORS at the tick cadence, sends the master seat one urgent inbox item per
starvation and is listed as a health finding in swarm status. The saved state marks each starvation once alarmed, so a
later pass sends nothing for it; a completion or a new first miss clears the mark.
"""

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any

from scripts.inbox.seats import seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.inbox.store import DuplicateItem, InboxStore
from scripts.swarm import timing
from scripts.swarm.health.findings import Finding

KEY = "step-starvation"
RECORDS = "tick:records"
KIND = "step starvation"
SENDER = "swarm"
MASTER = "master"
WINDOWS = 3
READ_LIMIT = 2000
TIMED = "tick:steps"
TIMED_LIMIT = 20_000
COMPLETED = frozenset({"ok", "late"})
CUT = "cut"
SUCCESS = "success"
SPOKEN = "%d %B %H:%M UTC"
ENTRY_ID = re.compile(r"(?P<ms>\d+)-(?P<seq>\d+)")
_PASS_READS: dict[tuple[str, str], dict[str, Any]] = {}


def read(store: Any, slug: str) -> dict[str, Any]:
    """Return the saved state: the records cursor, each step's completion or miss entry and each step's window."""
    raw = store.redis.get(store.key(slug, KEY))
    return dict[str, Any](json.loads(raw)) if raw else {}


def _save(store: Any, slug: str, state: Mapping[str, Any]) -> None:
    store.redis.set(store.key(slug, KEY), json.dumps(state))


def completed(row: Mapping[str, Any]) -> bool:
    """Return whether a pass record ``row`` is a run that ended: ok, or late without being abandoned."""
    return row.get("outcome") in COMPLETED and not row.get("abandoned")


def note(steps: dict[str, dict[str, int]], row: Mapping[str, Any], at: int) -> None:
    """Fold one pass record ``row`` journaled at ``at`` into ``steps``: a completion resets its step, a run that did not
    complete starts or extends its misses, a rested row or one older than the step's completion leaves it."""
    name = str(row["step"])
    if completed(row):
        steps[name] = {"done": at}
        return
    if row.get("rested") or at < steps.get(name, {}).get("done", at):
        return
    entry = steps.setdefault(name, {})
    entry.setdefault("missed", at)
    entry["misses"] = entry.get("misses", 0) + 1


def _position(entry: str) -> tuple[int, int]:
    """Return the millisecond and sequence of stream entry id ``entry``."""
    found = ENTRY_ID.fullmatch(entry)
    if found is None:
        raise ValueError(f"not a stream entry id: {entry}")
    return int(found["ms"]), int(found["seq"])


def _read_with_rows(store: Any, slug: str, at: int) -> tuple[dict[str, Any], str, list[tuple[str, dict[str, Any]]]]:
    """Return the saved state, its cursor and the newest pass record rows after the cursor, oldest first; the first
    read's cursor is ``at``. A pass adds far fewer rows than ``READ_LIMIT``, so the cursor is read first and the rest of
    the journal stays unread."""
    state = read(store, slug)
    cursor = str(state.get("cursor") or f"{at}-0")
    _position(cursor)
    newest = store.redis.xrevrange(store.key(slug, RECORDS), min=f"({cursor}", count=READ_LIMIT)
    rows = [(str(entry), dict[str, Any](json.loads(fields["record"]))) for entry, fields in reversed(newest)]
    return state, cursor, rows


def _ended(store: Any, slug: str, since: str, inside: Collection[str]) -> dict[tuple[str, str], int]:
    """Return when each run of a step of ``inside`` whose own timed row since entry ``since`` reads success ended, by
    its pass and step."""
    newest = store.redis.xrevrange(store.key(slug, TIMED), min=since, count=TIMED_LIMIT)
    rows = [(str(entry), dict[str, Any](json.loads(fields["record"]))) for entry, fields in newest]
    return {
        (str(row.get("pass_id")), str(row["step"])): _position(entry)[0]
        for entry, row in rows
        if row["step"] in inside and "budget_s" in row and row.get("outcome") == SUCCESS
    }


def _fold(
    steps: dict[str, dict[str, int]],
    cut: dict[str, str],
    rows: list[tuple[str, dict[str, Any]]],
    ended: Mapping[tuple[str, str], int],
    inside: Collection[str],
) -> dict[str, str]:
    """Fold ``rows`` into ``steps``, each cut run that ``ended`` holds as a completion when it ended, and return the
    pass of each cut run still open: those of ``cut`` and of ``rows`` whose step has not completed since."""
    for name, run in cut.items():
        if (run, name) in ended:
            steps[name] = {"done": ended[run, name]}
    for entry, row in rows:
        name, run = str(row["step"]), str(row.get("pass_id"))
        if row.get("outcome") == CUT and (run, name) in ended:
            steps[name] = {"done": ended[run, name]}
            continue
        note(steps, row, _position(entry)[0])
        if row.get("outcome") == CUT and name in inside:
            cut = {**cut, name: run}
    return {name: run for name, run in cut.items() if "missed" in steps.get(name, {}) and (run, name) not in ended}


def observe(
    store: Any, slug: str, at: int, windows: Mapping[str, float], inside: Collection[str] = frozenset()
) -> dict[str, Any]:
    """Read the pass records journaled since the cursor into each step's last completion or misses, keep ``windows``
    and each alarm mark whose step still has that first miss, and save the state; the first read starts at ``at``.

    A row reads cut when the lane ended before the run did. A cut run of a step of ``inside``, whose work is done
    inside its run, completes once its own timed row reads success. Those rows are read only while such a run is open,
    back to the cursor before the last one, since a slow lane row is journaled after the read of its pass.
    """
    state, cursor, rows = _read_with_rows(store, slug, at)
    steps = dict[str, dict[str, int]](state.get("steps", {}))
    cut = dict[str, str](state.get("cut", {}))
    since = str(state.get("before") or cursor)
    sought = cut or any(row.get("outcome") == CUT and row["step"] in inside for _, row in rows)
    cut = _fold(steps, cut, rows, _ended(store, slug, since, inside) if sought else {}, inside)
    alarmed = {
        name: missed
        for name, missed in dict[str, int](state.get("alarmed", {})).items()
        if steps.get(name, {}).get("missed") == missed
    }
    newest = rows[-1][0] if rows else cursor
    state = {"cursor": newest, "before": cursor, "steps": steps, "windows": dict(windows)}
    state |= ({"alarmed": alarmed} if alarmed else {}) | ({"cut": cut} if cut else {})
    _save(store, slug, state)
    return state


def starved(state: Mapping[str, Any], at: int) -> list[tuple[str, dict[str, int], float]]:
    """Return each step whose first miss since its last completion is three windows or more before ``at``."""
    windows = dict[str, float](state.get("windows", {}))
    return [
        (name, entry, windows[name])
        for name, entry in sorted(dict[str, dict[str, int]](state.get("steps", {})).items())
        if "missed" in entry and name in windows and at - entry["missed"] >= WINDOWS * windows[name] * 1000
    ]


def _spoken(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime(SPOKEN)


def _evidence(entry: Mapping[str, int], window: float) -> tuple[str, ...]:
    last = _spoken(entry["done"]) if "done" in entry else "never since the watch began"
    return (
        f"Last completed run: {last}",
        f"{entry['misses']} passes since ran it without a completed run, the first at {_spoken(entry['missed'])}",
        f"Window {window:g}s from budgets.FLOORS; three windows is {WINDOWS * window:g}s",
    )


def _summary(name: str, entry: Mapping[str, int], at: int) -> str:
    since = entry.get("done", entry["missed"])
    return f"Tick step {name} has not completed for {(at - since) // 60_000} minutes"


def _finding(name: str, entry: Mapping[str, int], window: float, at: int) -> Finding:
    summary, evidence = _summary(name, entry, at), _evidence(entry, window)
    return Finding(KIND, name.replace(" ", "-"), summary, evidence, "three windows", entry["misses"])


def pass_read(store: Any, slug: str) -> dict[str, Any]:
    """Return the saved state, read once per tick pass for each swarm and directly outside a pass."""
    current = timing.PASS.get()
    if current is None:
        return read(store, slug)
    key = (str(current["pass_id"]), slug)
    if key not in _PASS_READS:
        for stale in [found for found in _PASS_READS if found[0] != key[0]]:
            del _PASS_READS[stale]
        _PASS_READS[key] = read(store, slug)
    return _PASS_READS[key]


def findings(store: Any, slug: str, at: int) -> list[Finding]:
    """Return one health finding per starved tick step: the step, its last completion and the passes since."""
    return [_finding(name, entry, window, at) for name, entry, window in starved(pass_read(store, slug), at)]


def alarm(store: Any, slug: str, state: Mapping[str, Any], at: int) -> list[str]:
    """Send the master seat one urgent inbox item per starved step and starvation not yet alarmed, mark each one sent
    or already sent in the saved state, and return a line per item sent; a send that fails leaves its step unmarked."""
    master = str(seat_address(slug, MASTER))
    alarmed = dict[str, int](state.get("alarmed", {}))
    lines: list[str] = []
    try:
        for name, entry, window in starved(state, at):
            if alarmed.get(name) == entry["missed"]:
                continue
            summary = _summary(name, entry, at)
            text = f"URGENT: {summary} on swarm {slug}. Evidence: {'; '.join(_evidence(entry, window))}."
            item_id = hashlib.sha256(f"{KEY}:{slug}:{name}:{entry['missed']}".encode()).hexdigest()[:12]
            try:
                InboxStore(store.redis).send(
                    SENDER, master, text, ref=f"{KEY}:{slug}:{name}:{entry['missed']}", item_id=item_id
                )
            except DuplicateItem:
                alarmed[name] = entry["missed"]
                continue
            alarmed[name] = entry["missed"]
            lines.append(f"step starvation: alarmed {master}: {summary}")
    finally:
        if alarmed != state.get("alarmed", {}):
            _save(store, slug, {**state, "alarmed": alarmed})
    return lines


def step(
    store: Any, slug: str, at: int, windows: Mapping[str, float], inside: Collection[str] = frozenset()
) -> list[str]:
    """Record each step's last completed run from the pass records and alarm the master for each starved step; a cut
    run of a step of ``inside`` completes when it ends."""
    return alarm(store, slug, observe(store, slug, at, windows, inside), at)
