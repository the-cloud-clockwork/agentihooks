from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from collections.abc import Generator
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
    def step(self, name: str) -> Generator[None]:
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
                self.missing = [part for part in self.missing if part != f"{name}.seconds"]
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


def _receipts(record: dict[str, Any], history: Path | None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if history is not None:
        try:
            with history.open("rb") as handle:
                offset = max(0, handle.seek(0, 2) - 1048576)
                handle.seek(offset)
                if offset:
                    handle.readline()
                for line in handle:
                    try:
                        prior = json.loads(line)
                    except ValueError:
                        continue
                    if prior.get("init") is True and prior.get("started_at") and prior.get("revisions"):
                        records.append(prior)
        except OSError:
            records = []
    if record.get("init") is True and not any(item["started_at"] == record["started_at"] for item in records):
        records.append(record)
    return records


def _record_task(ledger: Any, slug: str, task_id: str, record: dict[str, Any]) -> bool:
    task = ledger.task(slug, task_id)
    if not task:
        return False
    proof = dict(task.get("proof") or {})
    text = "Hourly install completion\n" + json.dumps(record, sort_keys=True)
    previous = proof.get("output", "")
    if text in previous:
        return True
    proof["output"] = "\n\n".join(part for part in (previous, text) if part)
    updated = ledger.update_task(
        slug,
        task_id,
        {"proof": proof},
        by=AUTHOR,
        if_match={"claimed_by": task.get("claimed_by", ""), "claim_generation": task.get("claim_generation", 0)},
    )
    return text in updated.get("proof", {}).get("output", "")


def _stands(shared: Any, slug: str, request: dict[str, Any]) -> bool:
    """Whether the wait of ``request`` still holds its agent, or the task its agent parked on it and left."""
    from scripts.swarm import idle, long_wait

    name, held = request["name"], request["wait"]
    return idle.wait(shared.redis, slug, name) == held or long_wait.parked(shared, slug, request["task"], name, held)


def publish(record: dict[str, Any], repos: list[Path], history: Path | None = None) -> None:
    from scripts.swarm import hash_pages, store
    from scripts.swarm.ledger_client import LedgerClient

    records = _receipts(record, history)
    if not records:
        return
    try:
        shared = store.connect()
        ledger = LedgerClient(service=True)
        for slug in shared.slugs():
            key = _key(slug, "waiting")
            for token, raw in hash_pages.fields(shared.redis, key).items():
                try:
                    request = json.loads(raw)
                    if not _stands(shared, slug, request):
                        shared.redis.hdel(key, token)
                        continue
                    matched = next((item for item in records if _matching(item, repos, request["wait"])), None)
                    if matched is None:
                        continue
                    if not _record_task(ledger, slug, request["task"], matched):
                        continue
                    if _stands(shared, slug, request):
                        shared.redis.set(_key(slug, f"result:{token}"), json.dumps(matched), ex=RESULT_TTL)
                    shared.redis.hdel(key, token)
                except Exception:
                    continue
    except Exception:
        return
