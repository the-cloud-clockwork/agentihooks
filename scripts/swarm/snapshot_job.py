"""The automatic snapshot as a detached job the tick starts and never waits for, one job per swarm under its lock."""

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping

from scripts import owned_launches
from scripts.swarm import snapshot
from scripts.swarm.store import RedisStore, connect
from scripts.tick import pool

LOCK_MS = 30 * 60_000


def now_ms():
    return int(time.time() * 1000)


def lock_key(store, slug):
    return store.key(slug, "snapshot-lock")


def log_path(slug):
    return snapshot.path(slug).parent / "snapshot-job.log"


def spawn(slug: str) -> None:
    log = log_path(slug)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as errors:
        owned_launches.job(
            lambda: subprocess.Popen(
                [sys.executable, "-m", "scripts.swarm.snapshot_job", slug],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                start_new_session=True,
            )
        )


def start(store: RedisStore, slug: str, now_ms: int, environ: Mapping[str, str]) -> bool:
    """Launch the job when a snapshot is due and no job holds the lock; never waits for it."""
    if not snapshot.due(store, slug, now_ms, environ) or store.redis.exists(lock_key(store, slug)):
        return False
    pool.hand_over("snapshot", lambda: spawn(slug))
    return True


def run(store, slug, now_ms, environ, run=subprocess.run):
    """Take the due snapshot under the swarm's snapshot lock; returns its file, or None when held or not due."""
    key, token = lock_key(store, slug), uuid.uuid4().hex
    if not store.redis.set(key, token, nx=True, px=LOCK_MS):
        return None
    try:
        return snapshot.auto(store, slug, now_ms, environ, run)
    finally:
        _release(store, key, token)


def _release(store: RedisStore, key: str, token: str) -> None:
    from scripts.storage.errors import Changed

    with store.redis.pipeline() as pipe:
        try:
            pipe.watch(key)
            if pipe.get(key) != token:
                return
            pipe.multi()
            pipe.delete(key)
            pipe.execute()
        except Changed:
            return


def main(argv):
    run(connect(), argv[0], now_ms(), os.environ)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
