"""The GitHub, Langfuse and Grafana reading refreshes as a detached job the tick starts and never waits for."""

import faulthandler
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from scripts.swarm import snapshot, snapshot_job
from scripts.swarm.store import RedisStore, connect

if TYPE_CHECKING:
    from scripts.swarm.ledger_client import LedgerClient

LOCK_MS = 15 * 60_000
LIMIT_S = LOCK_MS // 1000 - 60
START_EVERY_MS = 5 * 60_000


def now_ms():
    return int(time.time() * 1000)


def lock_key(store, slug):
    return store.key(slug, "refresh-lock")


def started_key(store, slug):
    return store.key(slug, "refresh-started")


def log_path(slug):
    return snapshot.path(slug).parent / "refresh-job.log"


def spawn(slug):
    log = log_path(slug)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as errors:
        subprocess.Popen(
            [sys.executable, "-m", "scripts.swarm.refresh_job", slug],
            stdin=subprocess.DEVNULL,
            stdout=errors,
            stderr=errors,
            start_new_session=True,
        )


def start(store, slug):
    if store.redis.exists(lock_key(store, slug)):
        return False
    if not store.redis.set(started_key(store, slug), 1, nx=True, px=START_EVERY_MS):
        return False
    spawn(slug)
    return True


def _logged_step(slug: str, name: str, refresh: Callable[[], list[str]]) -> Callable[[], list[str]]:
    def step() -> list[str]:
        print(f"{slug}: step {name} started", file=sys.stderr, flush=True)
        return refresh()

    return step


def refreshes(store: RedisStore, slug: str, ledger: "LedgerClient", now_ms: int) -> list[Callable[[], list[str]]]:
    """Every refresh of the swarm in order. The GitHub steps get the repository by the owner and name its settings
    hold, so they need no checkout folder, and by its checkout path only when the settings name none on GitHub."""
    from scripts.ci_budget import defects, flakes
    from scripts.doctor import cli as doctor
    from scripts.swarm import ci_speed, grafana_alerts, langfuse, queue_priority, release_wait

    config = store.config(slug)
    located = replace(config, repo=release_wait.repository(config) or config.repo)
    from scripts.swarm import timing

    steps = [
        ("queue priority", lambda: queue_priority.refresh(store, slug, ledger.state(slug)["tasks"], ledger)),
        ("ci speed", lambda: ci_speed.refresh(slug, located, store, now_ms)),
        ("defects", lambda: defects.refresh(slug, located, store, now_ms)),
        ("flakes", lambda: flakes.refresh(slug, located, store, ledger, now_ms)),
        ("langfuse", lambda: langfuse.refresh(store, slug, now_ms)),
        ("grafana alerts", lambda: grafana_alerts.refresh(store.redis, slug, now_ms)),
    ]
    if config.template == "doctor":
        steps.insert(0, ("doctor", lambda: timing.call(doctor.timer, store, slug, now_ms, True)))
    return [_logged_step(slug, name, refresh) for name, refresh in steps]


def run(store, slug, ledger, now_ms):
    """Every due refresh under the swarm's refresh lock; returns their actions, or None when this hive lost the
    swarm's lease or another job holds the lock."""
    from scripts.swarm import commands, lease

    held = lease.current(store, slug)
    if held is None or held.owner != commands.hive_id():
        return None
    key, token = lock_key(store, slug), uuid.uuid4().hex
    if not store.redis.set(key, token, nx=True, px=LOCK_MS):
        return None
    from scripts.swarm import timing

    actions = []
    try:
        with lease.kept(store, slug, held), timing.tick(slug):
            for refresh in refreshes(store, slug, ledger, now_ms):
                actions += refresh()
        return actions
    finally:
        snapshot_job._release(store, key, token)


def main(argv: list[str]) -> int:
    """Run the job for the swarm in ``argv``, ending the process with every thread's stack in the job's log once it has
    run ``LIMIT_S``. The limit counts from before the lock is taken, so the job always ends before its lock expires."""
    from scripts.swarm.ledger_client import LedgerClient

    faulthandler.dump_traceback_later(LIMIT_S, exit=True, file=2)
    try:
        for action in run(connect(), argv[0], LedgerClient(), now_ms()) or []:
            print(f"{argv[0]}: {action}")
    finally:
        faulthandler.cancel_dump_traceback_later()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
