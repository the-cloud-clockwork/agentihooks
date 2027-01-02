import os
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.gates import push_stop
from scripts.gates.base import Call, Who
from scripts.swarm.naming import build, plain


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, text=True, check=True, timeout=5
    ).stdout.strip()


def _commit(path: Path, name: str) -> str:
    (path / name).write_text(name)
    _git(path, "add", name)
    _git(path, "commit", "-qm", name)
    return _git(path, "rev-parse", "HEAD")


def _copies(folder: Path, branch: str) -> tuple[Path, Path, Path]:
    remote, seed, root = folder / "origin.git", folder / "seed", folder / "trees"
    _git(folder, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(folder, "init", "-q", "-b", "dev", str(seed))
    _git(seed, "remote", "add", "origin", str(remote))
    _commit(seed, "base")
    _git(seed, "push", "-q", "origin", "dev")
    old = root / "repo" / branch
    _git(seed, "worktree", "add", "-qb", branch, str(old), "dev")
    head = _commit(old, "work")
    _commit(seed, "advance")
    newer = old.with_name(f"{branch}-2")
    _git(seed, "worktree", "add", "-qb", newer.name, str(newer), "dev")
    _git(newer, "cherry-pick", head)
    _git(newer, "push", "-q", "origin", newer.name)
    _git(seed, "remote", "set-url", "--push", "origin", str(remote))
    _git(seed, "remote", "set-url", "origin", "https://github.com/proof/stop.git")
    return root, old, newer


def _stop(root: Path, old: Path, newer: Path) -> bool:
    name = build("engineer", "a1b2c3", 1)
    who = Who(name=name, swarm="stop-proof", lane="eng", task="proof")
    now = int(time.time() * 1000)
    url = "https://github.com/proof/stop/actions/runs/123"
    held = {"until": now + 60_000, "on": {"kind": "checks", "target": url}}
    metadata: dict[str, Any] = {"head_sha": _git(newer, "rev-parse", "HEAD"), "status": "in_progress"}
    metadata["repository"] = {"full_name": "proof/stop"}
    task = {"id": who.task, "kind": "code", "pr_url": ""}

    def state(slug: str) -> dict[str, Any]:
        return {"tasks": [task], "_meta": {"events": []}}

    ledger = SimpleNamespace(state=state)
    gate = push_stop.PushStop(connect=lambda: SimpleNamespace(redis=object()), ledger=lambda: ledger, root=root)
    with ExitStack() as stack:
        for method in ("frozen", "paused", "reviewing", "unrecorded"):
            stack.enter_context(patch.object(gate, method, return_value=False if method != "unrecorded" else True))
        stack.enter_context(patch.object(gate, "held", return_value=f"refused in {old}"))
        stack.enter_context(patch.object(gate, "settle"))
        stack.enter_context(patch.object(gate, "notify"))
        stack.enter_context(patch("scripts.swarm.idle.wait", return_value=held))
        stack.enter_context(patch.object(push_stop, "run_metadata", return_value=metadata))
        publication = stack.enter_context(patch.object(push_stop, "push", return_value=False))
        first = gate.decide(Call(""), who, None)
        publication.assert_not_called()
        metadata["head_sha"] = "0" * 40
        wrong_head = gate.decide(Call(""), who, None)
        metadata["head_sha"] = _git(newer, "rev-parse", "HEAD")
        (old / "dirty").write_text("unpublished")
        dirty = gate.decide(Call(""), who, None)
        (old / "dirty").unlink()
        _commit(old, "unique")
        unique = gate.decide(Call(""), who, None)
    return (
        first.allowed
        and url in first.reason
        and not wrong_head.allowed
        and not dirty.allowed
        and not unique.allowed
        and str(old) in unique.reason
    )


def holds() -> bool:
    settings = {
        "GIT_AUTHOR_NAME": "Stop proof",
        "GIT_AUTHOR_EMAIL": "stop@example.invalid",
        "GIT_COMMITTER_NAME": "Stop proof",
        "GIT_COMMITTER_EMAIL": "stop@example.invalid",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    try:
        with TemporaryDirectory(prefix="push-stop-proof-") as folder, patch.dict(os.environ, settings):
            root, old, newer = _copies(Path(folder), plain(build("engineer", "a1b2c3", 1)))
            return _stop(root, old, newer)
    except (OSError, ValueError, subprocess.SubprocessError, AssertionError):
        return False
