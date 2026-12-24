"""Memory replay of the ledger reads one hub process makes, over a synthetic ledger with the live ledger's shape.

``build`` stores the ledger in a scratch folder, ``claim`` writes claims from another process as a second hub would,
and ``measure`` prints one JSON line per hub operation with the resident memory before, at the peak of and after it.
The shape file holds field names, lengths and counts only, never a value of the live ledger.
"""

import ctypes
import functools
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


class Hub:
    """The ledger clients one hub process holds over one repository, and the writes another hub makes meanwhile."""

    def __init__(self) -> None:
        from scripts.swarm import readiness
        from scripts.swarm.ledger_client import LedgerClient

        self.client = LedgerClient(service=True)
        self.stored = repository()
        self.source = readiness.Source(ledger=self.client)
        self.written = 0

    def gate(self) -> Any:
        from scripts.swarm import admission_view

        return self.client.focus_verdicts(SLUG, admission_view.NO_TASK)

    def others(self, writes: int) -> None:
        before = self.stored.generation(SLUG)
        subprocess.run([sys.executable, __file__, "claim", str(self.written), str(writes)], check=True)
        self.written += writes
        assert self.stored.generation(SLUG) == before + writes

    def forget_changes(self) -> None:
        with self.stored.connect() as connection, connection:
            connection.execute("DELETE FROM row_changes WHERE slug=?", (SLUG,))

    def admission(self, n: int = 0) -> Any:
        """The ledger reads of one admission of a task that is no plan, in the order admit makes them."""
        from scripts.swarm import admission_view

        task = f"t{n}"
        row = self.client.task(SLUG, task) or {}
        running = self.client.tasks_where(SLUG, states=admission_view.RUNNING, fields=admission_view.RUNNING_FIELDS)
        phase = self.client.item(SLUG, f"phases/{row['phase']}") if row.get("phase") else None
        meta = self.client.metadata(SLUG)
        verdict = self.client.focus_verdicts(SLUG, f"tasks/{task}")
        assert row and verdict is not None
        return row, running, phase, meta, verdict

    def admissions(self, count: int) -> list[Callable[[], Any]]:
        return [functools.partial(self.admission, n) for n in range(count)]


def requests(hub: Hub) -> None:
    measured("new process, no host copy: first gate read, whole load from rows", hub.gate)
    measured("gate read, copy current", hub.gate)
    measured("one admission's ledger reads", hub.admission)
    for count in (2, 4, 8):
        measured(f"{count} admissions' ledger reads at once", functools.partial(together, hub.admissions(count)))
    hub.others(1)
    measured("one admission, one write behind", hub.admission)
    hub.others(8)
    measured("four admissions at once, eight writes behind", functools.partial(together, hub.admissions(4)))


def copies(hub: Hub) -> None:
    from scripts.swarm_ledger.repository import fragments

    hub.gate()
    hub.others(1)
    measured("gate read one write behind: refresh, no host copy", hub.gate)
    hub.others(8)
    measured("gate read eight more writes behind: refresh, host copy written", hub.gate)
    held = hub.stored.current(SLUG)
    measured("part: the entry's text as one string", lambda: held.text)
    whole = held.text
    measured("part: that string encoded to bytes", whole.encode)
    del whole
    measured("part: host copy written again", lambda: hub.stored.copies.keep(SLUG, held, True))
    measured("contrast: the same text joined as bytes, first time", lambda: fragments.exported(held.fragments))


def source(hub: Hub) -> None:
    from scripts.swarm import readiness
    from scripts.swarm_ledger import ledger as ledger_module
    from scripts.swarm_ledger.api import client as api_client
    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository import entry

    hub.gate()
    read = functools.partial(hub.source.state, SLUG)
    measured("first full export into the hub's Source", read)
    measured("Source read, revision unchanged", read)
    hub.others(1)
    hub.gate()
    measured("Source read one write behind", read)
    file = api_client.export_file(ledger_module.base(SLUG), SLUG)
    kept = measured("part: stored export file read and parsed", lambda: api_client.read_export_file(file), keep=True)
    print(json.dumps({"export_file_bytes": file.stat().st_size}), flush=True)
    measured("part: private copy of the parsed export", functools.partial(entry.thawed, kept[1]))
    measured("part: export file written", functools.partial(api_client.write_export_file, file, *kept))
    del kept
    exports = routes.export_text, routes.export_changes
    measured("part: whole export text", lambda: hub.stored.export_since(SLUG, 0, *exports))
    second = readiness.Source(ledger=hub.client)
    measured("second Source, first read", lambda: second.state(SLUG))
    hub.others(8)
    measured(
        "four admissions and one Source read at once, eight writes behind",
        lambda: together([*hub.admissions(4), read]),
    )


def reload(hub: Hub) -> None:
    from scripts.swarm_ledger.repository import sqlite

    hub.gate()
    read = functools.partial(hub.source.state, SLUG)
    read()
    hub.others(1)
    hub.forget_changes()
    measured("gate read, change records gone: whole load beside the old copy, host copy written", hub.gate)
    with hub.stored.connect() as connection, connection:
        connection.execute("BEGIN")
        measured("part: whole load from rows", lambda: sqlite.load(connection, SLUG))
    hub.others(1)
    hub.forget_changes()
    measured(
        "four admissions and one Source read at once, change records gone",
        lambda: together([*hub.admissions(4), read]),
    )


def probe(hub: Hub) -> None:
    """A second process in the hub's pod, as the killed pod held: the whole task collection, no write meanwhile."""
    measured("second process: whole task collection, ledger still", lambda: hub.client.tasks(SLUG), keep=True)


def probe_moved(hub: Hub) -> None:
    """The same read with one write of another hub between two pages, which sends it to the whole export."""
    from scripts.tick.adapters import database_ledger

    answer, paths = database_ledger.request, []

    def answered(slug: str, path: str, payload: Doc | None = None) -> Doc:
        paths.append(path.partition("?")[0])
        if len(paths) == 5:
            hub.others(1)
        return answer(slug, path, payload)

    database_ledger.request = answered
    read = functools.partial(hub.client.tasks, SLUG)
    measured("second process: whole task collection, one write between two pages", read, keep=True)
    print(json.dumps({"reads": {path: paths.count(path) for path in dict.fromkeys(paths)}}), flush=True)


def probe_gate(hub: Hub) -> None:
    measured("second process, host copy on disk: first gate read", hub.gate)


GROUPS = {
    "requests": requests,
    "copies": copies,
    "source": source,
    "reload": reload,
    "probe": probe,
    "probe_moved": probe_moved,
    "probe_gate": probe_gate,
}


def measure(group: str) -> None:
    if group.startswith("probe"):
        subprocess.run([sys.executable, __file__, "warm"], check=True)
    GROUPS[group](Hub())


def main(argv: list[str]) -> None:
    {
        "build": lambda: build(float(argv[1])),
        "claim": lambda: claim(int(argv[1]), int(argv[2])),
        "warm": lambda: Hub().gate(),
        "measure": lambda: measure(argv[1]),
    }[argv[0]]()


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "scripts" / "swarm_ledger")]
    main(sys.argv[1:])
