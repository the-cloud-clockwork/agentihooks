"""Live check that a ledger write copies no whole ledger while it holds the ledger lock: the first write of a process
and one with an old copy make theirs before the lock, and a refused plan batch is undone from the parts it left alone.
It writes a throwaway SQLite ledger in a child whose home is a temporary folder and that knows no ledger database."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SLUG = "probe"
CONTENT = {"title": "Probe", "phases": [{"title": "Proof", "description": "d"}, {"title": "Quiet", "description": "d"}]}
BATCH = [
    {"op": "plan_add", "id": "plan", "by": "planner", "plan": "new", "title": "New"},
    {"op": "phase_update", "id": "named", "by": "planner", "item": "phases/p1", "fields": {"title": "Changed"}},
    {"op": "phase_update", "id": "gone", "by": "planner", "item": "phases/gone", "fields": {"title": "Gone"}},
]


def copied_before() -> bool:
    """Whether the first write of a process and one whose copy is too old to refresh each copy the ledger once, with the
    lock free, and a refused plan batch changes nothing and leaves the untouched phase the same object. The copy is too
    old once another store wrote so often that the change log no longer tells what changed since."""
    from scripts.swarm_ledger import storage
    from scripts.swarm_ledger.repository import entry

    copying, held, lines = entry.writing, cast("list[bool]", []), 0
    with tempfile.TemporaryDirectory() as home:
        cast(Any, storage.build(Path(home) / "ledger.sqlite3")).create(SLUG, CONTENT, size="swarm")
        repository, other = (cast(Any, storage.build(Path(home) / "ledger.sqlite3")) for _ in range(2))

        def seen(*args: Any) -> dict[str, Any]:
            held.append(repository.domain.LOCK.locked())
            return copying(*args)

        def write(writer: Any) -> int:
            text = f"line {lines}"
            writer.apply_ops(SLUG, ops=[{"op": "add", "id": text, "thread": "chat", "text": text}], copy_state=False)
            return lines + 1

        entry.writing = seen
        try:
            lines = write(repository)
            copied = repository.generation(SLUG)
            while other.touched_parts(SLUG, copied)[1] is not None:
                lines = write(other)
            lines = write(repository)
            quiet = repository.current(SLUG).writer["phases"][1]
            _, rejected = repository.apply_ops(SLUG, ops=BATCH)
        finally:
            entry.writing = copying
        kept = repository.current(SLUG).writer["phases"][1] is quiet
        stored = cast(Any, storage.build(Path(home) / "ledger.sqlite3")).get_document(SLUG)
    undone = [phase["title"] for phase in stored["phases"]] == ["Proof", "Quiet"] and not stored["plans"]
    return held == [False] * 3 and kept and undone and len(rejected) == len(BATCH) and len(stored["chat"]) == lines


def before_lock() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks"}
        env.pop(URL, None)
        command = [sys.executable, "-m", "scripts.feature_checks.ledger_copy_before_lock"]
        try:
            child = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not copied_before())
