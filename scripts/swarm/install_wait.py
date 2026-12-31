from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

COMMIT_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/commit/([0-9a-f]{40})")
AUTHOR = "agentihooks-reinstall"
RESULT_TTL = 172800


class Measurement:
    def __init__(self) -> None:
        self.started_at = datetime.now(UTC).isoformat()
        self.seconds: dict[str, float] = {}
        self.missing = ["init.seconds", "swarm_terminal.seconds", "rules_refresh.seconds"]

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        try:
            started = time.perf_counter()
        except Exception:
            started = None
        try:
            yield
        finally:
            try:
                if started is None:
                    raise ValueError("step start was not measured")
                self.seconds[name] = time.perf_counter() - started
            except Exception:
                self.missing.append(f"{name}.seconds")

    def record(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "ended_at": datetime.now(UTC).isoformat(),
            "steps_seconds": dict(self.seconds),
            "missing": list(self.missing),
        }


def repository_url(repo: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+)", result.stdout.strip())
    return f"https://github.com/{match[1].removesuffix('.git').lower()}" if match else ""


def contains(repo: Path, commit: str, revision: str) -> bool:
    try:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, revision],
            cwd=repo,
            capture_output=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _token(slug: str, name: str, held: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([slug, name, held], sort_keys=True).encode()).hexdigest()


def _key(slug: str, kind: str) -> str:
    from scripts.swarm.store import PREFIX

    return f"{PREFIX}:{slug}:install-{kind}"


def register(redis: Any, slug: str, name: str, task: str, held: dict[str, Any]) -> None:
    request = {"name": name, "task": task, "wait": held}
    redis.hset(_key(slug, "waiting"), _token(slug, name, held), json.dumps(request))


def resolution(redis: Any, slug: str, name: str, held: dict[str, Any]) -> str:
    raw = redis.get(_key(slug, f"result:{_token(slug, name, held)}"))
    if not raw:
        return ""
    record = json.loads(raw)
    return f"install {held['on']['target']}, completed at {record['ended_at']}; measured receipt recorded on its task"


def _matching(record: dict[str, Any], repos: list[Path], held: dict[str, Any]) -> bool:
    target = COMMIT_URL.fullmatch(held["on"]["target"])
    if not target or datetime.fromisoformat(record["started_at"]).timestamp() * 1000 < held["at"]:
        return False
    repository, commit = target.groups()
    for repo in repos:
        revision = record.get("revisions", {}).get(str(repo), "")
        if (
            revision
            and record.get("repository_urls", {}).get(str(repo)) == f"https://github.com/{repository.lower()}"
            and contains(repo, commit, revision)
        ):
            return True
    return False


def publish(record: dict[str, Any], repos: list[Path]) -> None:
    from scripts.swarm import idle, store
    from scripts.swarm.ledger_client import LedgerClient

    if record.get("init") is not True:
        return
    try:
        shared = store.connect()
        ledger = LedgerClient()
        for slug in shared.slugs():
            key = _key(slug, "waiting")
            for token, raw in shared.redis.hgetall(key).items():
                try:
                    request = json.loads(raw)
                    held, name = request["wait"], request["name"]
                    if idle.wait(shared.redis, slug, name) != held:
                        shared.redis.hdel(key, token)
                        continue
                    if not _matching(record, repos, held):
                        continue
                    ledger.comment_beside(
                        slug,
                        request["task"],
                        "Hourly install completion\n" + json.dumps(record, sort_keys=True),
                        AUTHOR,
                    )
                    if idle.wait(shared.redis, slug, name) == held:
                        shared.redis.set(_key(slug, f"result:{token}"), json.dumps(record), ex=RESULT_TTL)
                    shared.redis.hdel(key, token)
                except Exception:
                    continue
    except Exception:
        return
