import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

from scripts.swarm import naming

ROOT = Path(__file__).resolve().parents[2]
SLUG = "probe"
SECONDS = 60
AUTHOR = naming.build("engineer", "123456", 1)


def probe() -> bool:
    from scripts.swarm_ledger import storage
    from scripts.swarm_ledger.repository import tracked

    with tempfile.TemporaryDirectory() as home:
        path = Path(home) / "ledger.sqlite3"
        repo, other = (cast(Any, storage.build(path)) for _ in range(2))
        repo.create(SLUG, {"title": "Probe", "phases": [{"title": "Proof", "description": "d"}]}, size="swarm")
        repo._prepare(SLUG)
        binding, base = tracked.bound, other.generation(SLUG)
        seen: list[tuple[bool, bool]] = []

        def observed(fragment: Any) -> object:
            seen.append((repo.domain.LOCK.locked(), other.generation(SLUG) > base))
            return binding(fragment)

        tracked.bound = observed
        try:
            first, refused = repo.apply_ops(SLUG, ops=[{"op": "join", "id": "join", "by": AUTHOR}], copy_state=False)
            saved = json.loads(json.dumps(first))
            base = other.generation(SLUG)
            second, rejected = repo.apply_ops(
                SLUG,
                ops=[
                    {
                        "op": "task_add",
                        "id": "add",
                        "by": "swarm",
                        "task": "new",
                        "title": "Proof task",
                        "description": "word " * 40 + "\nProof: the stored outcome passes.",
                        "phase": "p1",
                        "lane": "eng",
                    }
                ],
                copy_state=False,
            )
        finally:
            tracked.bound = binding
        cached = repo.current(SLUG)
        stored = other.get_document(SLUG)
    return (
        bool(seen)
        and all(not held and committed for held, committed in seen)
        and not (refused or rejected)
        and (first == saved and stored == second == cached.writer)
    )


def check() -> bool:
    from scripts.swarm_ledger.repository.postgres import URL

    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "HOME": home, "AGENTIHOOKS_HOME": f"{home}/.agentihooks"}
        env.pop(URL, None)
        try:
            child = subprocess.run(
                [sys.executable, "-m", "scripts.feature_checks.ledger_writer_after_lock"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                timeout=SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(0 if probe() else 1)
