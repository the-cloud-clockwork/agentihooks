import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from scripts.swarm_v2.keyspace import Namespace, admits, installation, key, stamp, sweep_legacy


def _state_dir() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return Path(AGENTIHOOKS_HOME) / "brain" / "project-memory"


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value))
    temp.replace(path)


def namespace() -> Namespace:
    from hooks.config import AGENTIHOOKS_HOME
    from hooks.context.brain_adapter import brain_id

    return Namespace(installation(Path(AGENTIHOOKS_HOME)).installation_id, brain_id())


def _mismatch_path() -> Path:
    return _state_dir() / "cache-scope-mismatches.json"


def cache_scope_mismatch_total() -> int:
    return sum(_read(_mismatch_path()).values())


def _count(path: Path, name: str) -> None:
    from hooks.context.broadcast import _file_lock

    with _file_lock(path):
        counts = _read(path)
        counts[name] = counts.get(name, 0) + 1
        _write(path, counts)


def _scoped(path: Path, scope: Namespace, kind: str) -> dict:
    document = _read(path)
    if admits(document, scope, kind):
        return document
    if "namespace" in document:
        from hooks.common import log

        log("brain_project: cache scope mismatch", {"kind": kind})
        _count(_mismatch_path(), kind)
    return {}


def _feed_path(scope: Namespace) -> Path:
    return _state_dir() / f"{key(scope, 'feed')}.json"


def feed_file() -> Path:
    return _feed_path(namespace())


def store_feed(entries: list) -> None:
    from hooks.context.broadcast import _file_lock

    scope = namespace()
    path = _feed_path(scope)
    rows = [asdict(entry) for entry in entries]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    with _file_lock(path):
        _write(path, stamp(scope, "feed", {"hash": digest, "entries": rows}))
    sweep_legacy(_state_dir())
