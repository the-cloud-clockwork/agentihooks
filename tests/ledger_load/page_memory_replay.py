"""Memory replay of what an open ledger page makes the ledger server keep, over a synthetic ledger of the live shape."""

import ctypes
import gc
import itertools
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SLUG = "replay"
SHAPE = Path(__file__).with_name("hub_ledger_shape.json")
FILLER = "memory replay filler text for one stored ledger value " * 4000
WIDE = "\u27f7"
STAMP = 1_798_000_000_000
OPEN_EVERY = 40
COUNTER = itertools.count()
Doc = dict[str, Any]


def text(length: int, wide: int) -> str:
    """A distinct string of ``length`` characters, holding one character past Latin 1 when the live one does."""
    head = f"{next(COUNTER):x} "
    body = (head + FILLER[: max(0, length - len(head))])[:length]
    return body[:-1] + WIDE if wide and body else body


def made(shape: Any, links: dict[str, list[str]], key: str = "") -> Any:
    """One value of ``shape``: names kept, strings and numbers synthetic, links pointing at stored rows."""
    if isinstance(shape, list):
        ids = links.get(key)
        return ids[next(COUNTER) % len(ids)] if ids else text(shape[0], shape[1])
    if not isinstance(shape, dict):
        return shape
    if "e" in shape:
        return shape["e"]
    if "n" in shape:
        return STAMP + next(COUNTER) if shape["n"] == 13 else next(COUNTER) % 10 ** min(shape["n"], 6)
    if "l" in shape:
        return [made(item, links, key) for item in shape["l"]]
    return {(name if isinstance(name, str) else text(name, 0)): made(item, links, name) for name, item in shape["d"]}


def ledger(scale: float) -> Doc:
    """The synthetic ledger at ``scale`` of the live row counts."""
    shape = json.loads(SHAPE.read_text())

    def count(found: Doc) -> int:
        return max(len(found["templates"]), int(found["count"] * scale))

    phases = [f"p{n}" for n in range(count(shape["lists"]["phases"]))]
    tasks = [f"t{n}" for n in range(count(shape["lists"]["tasks"]))]
    plans = [f"plans/p{n}" for n in range(count(shape["lists"]["plans"]))]
    links = {"phase": phases, "plan": plans, "depends_on": tasks, "parked_on": tasks, "enhances": tasks}
    state: Doc = {"title": "Replay", "overview": "Replay", "orchestrator": "", "sources": [], "artifact_trash": []}
    for name, found in shape["lists"].items():
        rows: list[Doc] = []
        for n in range(count(found)):
            row = made(found["templates"][n % len(found["templates"])], links)
            if "id" in row:
                row["id"] = f"{name[0]}{n}"
            rows.append(row)
        state[name] = rows
    for n, task in enumerate(state["tasks"]):
        for name in ("merged_into", "slice", "group_members", "claimed_by", "pr_url"):
            task.pop(name, None)
        if n % OPEN_EVERY == 0:
            task.update(state="open", lane="eng", done=False)
            for name in ("depends_on", "parked_on", "kind", "change", "repairs", "enhancement", "enhances"):
                task.pop(name, None)
    state["freezes"] = [
        {**row, "verb": "focus" if n < 3 else "freeze", "target": f"tasks/t{n * OPEN_EVERY + 1}"}
        for n, row in enumerate(state["freezes"][:40])
    ]
    events = state.pop("events")
    for n, event in enumerate(events):
        event.update(rev=n + 1, target=f"tasks/t{n % len(tasks)}")
    meta: Doc = {"rev": len(events), "task_revision": len(events), "created_at": STAMP, "updated_at": STAMP}
    for name, found in shape["maps"].items():
        kept = [made(found["templates"][n % len(found["templates"])], {}) for n in range(count(found))]
        meta[name] = {f"{n:x}".ljust(found["key"], "k"): value for n, value in enumerate(kept)}
    state["_meta"] = {**meta, "events": events, "warnings": [], "seeds": {}, "events_ack": 0, "events_trimmed": 0}
    return state


def repository() -> Any:
    """The ledger repository every in process client of this process shares, with the hub's host copies."""
    from scripts.swarm_ledger import storage
    from scripts.swarm_ledger.repository import host_entries, sqlite

    found: Any = storage.default()
    assert type(found) is sqlite.SQLiteLedgerRepository
    if sqlite.SQLiteLedgerRepository.copies is None:
        sqlite.SQLiteLedgerRepository.copies = host_entries.Copies(host_entries.folder(os.environ), "replay")
    return found


def build(scale: float) -> None:
    from scripts.swarm_ledger.repository.rows import encode

    state = ledger(scale)
    stored = encode(state)
    found = repository()
    with found.connect() as connection, connection:
        found._insert(connection, SLUG, state, "token")
    print(json.dumps({"built_bytes": len(stored.encode()), "characters": len(stored), "tasks": len(state["tasks"])}))


def claim(first: int, writes: int) -> None:
    """Claims ``writes`` open tasks one write each, as another hub process does."""
    from scripts.swarm.ledger_client import LedgerClient

    client = LedgerClient(service=True)
    for n in range(first, first + writes):
        fields = {"state": "claimed", "claimed_by": "other"}
        client.update_task(SLUG, f"t{n * OPEN_EVERY}", fields, if_state=("open",))


def status(name: str) -> float:
    lines = Path("/proc/self/status").read_text().splitlines()
    return next(int(line.split()[1]) for line in lines if line.startswith(f"{name}:")) / 1024


def settle() -> None:
    gc.collect()
    ctypes.CDLL(None).malloc_trim(0)


def measured(name: str, operation: Callable[[], Any], keep: bool = False) -> Any:
    """Runs ``operation`` and prints memory before it, its peak and what stays once its answer is dropped."""
    settle()
    before = status("VmRSS")
    Path("/proc/self/clear_refs").write_text("5")
    begun = time.monotonic()
    answer = operation()
    took = time.monotonic() - begun
    peak, held = status("VmHWM"), status("VmRSS")
    if not keep:
        answer = None
    settle()
    line = {
        "operation": name,
        "before_mib": round(before),
        "peak_mib": round(peak),
        "jump_mib": round(peak - before),
        "at_end_mib": round(held),
        "after_mib": round(status("VmRSS")),
        "seconds": round(took, 1),
    }
    print(json.dumps(line), flush=True)
    return answer


def together(operations: list[Callable[[], Any]]) -> list[Any]:
    """The answers of the operations run at once, one thread each, as the hub's bus workers run requests."""
    gate = threading.Barrier(len(operations))
    answers: list[Any] = []
    failures: list[BaseException] = []

    def run(operation: Callable[[], Any]) -> None:
        gate.wait()
        try:
            answers.append(operation())
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(operation,)) for operation in operations]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if failures:
        raise failures[0]
    return answers


def keeper() -> None:
    from scripts.swarm_ledger import ledger_server
    from scripts.swarm_ledger.api import summary

    for name in summary.PART_READS:
        if name != "marks":
            ledger_server.ledger_section(SLUG, name)


def whole() -> None:
    from scripts.swarm_ledger import ledger_server

    ledger_server.stored.current(SLUG)


def others(first: int, writes: int) -> None:
    subprocess.run([sys.executable, __file__, "claim", str(first), str(writes)], check=True)


def forget() -> None:
    from scripts.swarm_ledger import ledger_server

    print(json.dumps({"copies_dropped": ledger_server.stored.forget()}), flush=True)


def visit(first: str) -> None:
    from scripts.swarm_ledger import ledger_server

    assert ledger_server.stored.exists(SLUG)
    if first == "keeper":
        measured("server start: page part keeper", keeper)
    measured("open page: whole ledger read by the stream follower", whole)
    measured("the same read again, no write", whole)
    others(0, 1)
    measured("the same read one write later", whole)
    measured("page closed, nothing asked, heap trimmed", lambda: None)
    measured("whole copies dropped with forget()", forget)
    if first != "keeper":
        measured("page part keeper after that", keeper)


def together_at_open() -> None:
    from scripts.swarm_ledger import ledger_server

    assert ledger_server.stored.exists(SLUG)
    measured("page part keeper and whole read at once", lambda: together([keeper, whole]))
    measured("whole copies dropped with forget()", forget)


GROUPS: dict[str, Callable[[], None]] = {
    "before_keeper": lambda: visit("page"),
    "since_keeper": lambda: visit("keeper"),
    "at_once": together_at_open,
}


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "scripts" / "swarm_ledger")]
    command, *rest = sys.argv[1:]
    if command == "build":
        build(float(rest[0]))
    elif command == "claim":
        claim(int(rest[0]), int(rest[1]))
    else:
        GROUPS[rest[0]]()
