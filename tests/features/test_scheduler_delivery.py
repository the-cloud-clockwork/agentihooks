import json
import os
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import CREATE_ENV, STORE_ENV
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler
from scripts.swarm import scheduled_tick
from scripts.swarm.store import RedisStore
from tests.features.conftest import Swarm
from tests.inbox import records_process


@pytest.mark.feature("scheduler-tick-delivery")
def test_scheduler_delivers_once_under_the_machine_lock_and_records_completion(
    swarm: Swarm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = Scheduler(RedisStateStore(swarm.store.redis, "scheduler"), machine=swarm.ledger.slug)
    slug = swarm.ledger.slug
    home = tmp_path / ".agentihooks"
    home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.setenv("FEATURE_PARENT_ONLY", "excluded")
    monkeypatch.setattr(scheduled_tick, "Scheduler", lambda: scheduler)
    monkeypatch.setattr(scheduled_tick, "command", lambda binary: [binary, "swarm", "tick"])
    calls: list[list[str]] = []

    def forbidden(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        pytest.fail(f"a second tick started while the machine lock was held: {argv}")

    def launch(
        argv: list[str], *, env: dict[str, str], pass_fds: tuple[int, ...], start_new_session: bool
    ) -> subprocess.Popen[bytes]:
        assert argv[-2:] == ["swarm", "tick"]
        assert start_new_session is True
        assert "FEATURE_PARENT_ONLY" not in env
        assert not {CREATE_ENV, STORE_ENV} & env.keys()
        calls.append(argv)
        assert scheduled_tick.main(forbidden) == 0
        assert scheduler.read(scheduled_tick.DELIVERED) == ""
        return subprocess.Popen(argv, env=env, pass_fds=pass_fds, start_new_session=start_new_session)

    with records_process.served(tmp_path / "ticked") as (client, url):
        store = RedisStore(client)
        store.create(replace(swarm.store.config(slug), state="paused", repo=str(tmp_path), snapshot_minutes=0))
        settings = {
            **{
                name: swarm.ledger.env[name]
                for name in ("LEDGER_DIR", "LEDGER_PORT", "LEDGER_AUTOSTART", "AGENTIHOOKS_DEPLOYMENT")
            },
            STORE_ENV: records_process.child_environ(home, url)[STORE_ENV],
            "AGENTIHOOKS_SWARM_DATABASE_URL": os.environ["AGENTIHOOKS_SWARM_DATABASE_URL"],
            "AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES": "0",
            "AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES": "0",
        }
        (home / "feature.env").write_text("".join(f"{name}={value}\n" for name, value in settings.items()))
        before = time.time()
        assert scheduled_tick.main(launch) == 0
        assert len(calls) == 1
        completed = store.redis.get(store.key(slug, "last-tick"))
    assert completed is not None
    assert int(completed) >= int(before * 1000)
    delivered = json.loads(scheduler.read(scheduled_tick.DELIVERED))
    assert delivered["root"] == str(scheduled_tick.ROOT)
    assert before <= delivered["at"] <= time.time()
