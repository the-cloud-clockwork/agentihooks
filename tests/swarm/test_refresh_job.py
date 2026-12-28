import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.ci_budget import defects, flakes
from scripts.swarm import (
    ci_speed,
    commands,
    grafana_alerts,
    langfuse,
    lease,
    ledger_client,
    queue_priority,
    refresh_job,
)
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm.client_class import client_class

REFRESH_SPAWN = True


class Ledger:
    def state(self, slug):
        return {"tasks": [{"id": f"{slug}-t1"}]}


@pytest.fixture
def store(monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 2, 1, repo_origin="github.com/o/r"))
    monkeypatch.setattr(commands, "hive_id", lambda: "home")
    assert lease.acquire(store, "sw", "home") is not None
    return store


@pytest.fixture
def called(monkeypatch):
    seen = []
    monkeypatch.setattr(ci_speed, "refresh", lambda *args: seen.append(("speed", args)) or [])
    monkeypatch.setattr(defects, "refresh", lambda *args: seen.append(("defects", args)) or ["updated"])
    monkeypatch.setattr(flakes, "refresh", lambda *args: seen.append(("flakes", args)) or ["filed"])
    monkeypatch.setattr(langfuse, "refresh", lambda *args: seen.append(("langfuse", args)) or [])
    monkeypatch.setattr(grafana_alerts, "refresh", lambda *args: seen.append(("grafana", args)) or ["fired"])
    monkeypatch.setattr(queue_priority, "refresh", lambda *args: seen.append(("queue", args)) or ["applied"])
    return seen


def test_the_job_runs_every_refresh_with_its_own_arguments(store, called):
    ledger = Ledger()
    assert refresh_job.run(store, "sw", ledger, 5) == ["applied", "updated", "filed", "fired"]
    config = replace(store.config("sw"), repo="o/r")
    assert called == [
        ("queue", (store, "sw", [{"id": "sw-t1"}], ledger)),
        ("speed", ("sw", config, store, 5)),
        ("defects", ("sw", config, store, 5)),
        ("flakes", ("sw", config, store, ledger, 5)),
        ("langfuse", (store, "sw", 5)),
        ("grafana", (store.redis, "sw", 5)),
    ]
    assert not store.redis.exists(refresh_job.lock_key(store, "sw"))


def test_doctor_detection_runs_in_the_background_job(store, called, monkeypatch):
    import json

    from scripts.doctor import cli as doctor
    from scripts.doctor import detect
    from scripts.swarm import timing

    store.update("sw", template="doctor")
    seen, events = [], []

    def timer(*args):
        seen.append(args)
        assert detect.collect({"health": lambda: []}) == ([], [])
        return ["detected"]

    monkeypatch.setattr(doctor, "timer", timer)
    monkeypatch.setattr(timing, "emit", lambda stream, line: events.append(json.loads(line)))
    assert refresh_job.run(store, "sw", Ledger(), 5) == ["detected", "applied", "updated", "filed", "fired"]
    assert seen == [(store, "sw", 5, True)]
    assert len(called) == 6
    assert [(row["slug"], row["phase"]) for row in events if row["step"] == "doctor.health"] == [
        ("sw", "started"),
        ("sw", "finished"),
    ]
    assert events[-1]["outcome"] == "success"
    assert timing.SWARM.get() is None


def test_a_failing_refresh_ends_the_job_and_frees_its_lock(store, called, monkeypatch):
    def broken(*args):
        raise RuntimeError("gh is gone")

    monkeypatch.setattr(defects, "refresh", broken)
    with pytest.raises(RuntimeError, match="^gh is gone$"):
        refresh_job.run(store, "sw", Ledger(), 5)
    assert [name for name, _ in called] == ["queue", "speed"]
    assert not store.redis.exists(refresh_job.lock_key(store, "sw"))


def test_a_held_lock_runs_nothing(store, called):
    store.redis.set(refresh_job.lock_key(store, "sw"), "other")
    assert refresh_job.run(store, "sw", Ledger(), 5) is None
    assert called == []
    assert store.redis.get(refresh_job.lock_key(store, "sw")) == "other"


def test_a_hive_without_the_swarm_lease_runs_nothing(store, called, monkeypatch):
    monkeypatch.setattr(commands, "hive_id", lambda: "elsewhere")
    assert refresh_job.run(store, "sw", Ledger(), 5) is None
    assert called == []
    assert not store.redis.exists(refresh_job.lock_key(store, "sw"))


def test_a_swarm_with_no_lease_runs_nothing(store, called):
    from scripts.swarm import fencing

    fencing.write(store, "sw", lambda doc: doc.update(lease=None))
    assert refresh_job.run(store, "sw", Ledger(), 5) is None
    assert called == []


def test_the_job_takes_its_lock_for_fifteen_minutes(store, monkeypatch):
    taken = []
    real = store.redis.set

    def recording(key, value, **kwargs):
        taken.append((key, kwargs))
        return real(key, value, **kwargs)

    monkeypatch.setattr(store.redis, "set", recording)
    monkeypatch.setattr(refresh_job, "refreshes", lambda *args: [])
    assert refresh_job.run(store, "sw", Ledger(), 5) == []
    assert taken == [(refresh_job.lock_key(store, "sw"), {"nx": True, "px": 900_000})]


def test_start_spawns_only_while_no_job_holds_the_lock(store, monkeypatch):
    spawned = []
    monkeypatch.setattr(refresh_job, "spawn", spawned.append)
    assert refresh_job.start(store, "sw") is True
    assert spawned == ["sw"]
    store.redis.set(refresh_job.lock_key(store, "sw"), "other")
    assert refresh_job.start(store, "sw") is False
    assert spawned == ["sw"]


def test_start_spawns_at_most_once_every_five_minutes(store, monkeypatch):
    spawned = []
    monkeypatch.setattr(refresh_job, "spawn", spawned.append)
    assert refresh_job.start(store, "sw") is True
    assert refresh_job.start(store, "sw") is False
    assert spawned == ["sw"]
    assert store.redis.get(refresh_job.started_key(store, "sw")) == "1"
    assert 299_000 <= store.redis.pttl(refresh_job.started_key(store, "sw")) <= 300_000
    store.redis.delete(refresh_job.started_key(store, "sw"))
    assert refresh_job.start(store, "sw") is True
    assert spawned == ["sw", "sw"]


def test_the_started_key_sits_under_the_swarm(store):
    assert refresh_job.started_key(store, "sw") == store.key("sw", "refresh-started")


def test_the_lock_key_sits_under_the_swarm(store):
    assert refresh_job.lock_key(store, "sw") == store.key("sw", "refresh-lock")


def test_the_job_log_sits_in_the_swarm_folder():
    assert refresh_job.log_path("sw") == Path.home() / ".agentihooks" / "swarm" / "sw" / "refresh-job.log"


def test_spawn_detaches_the_job_with_its_output_in_the_log(monkeypatch):
    launched = []

    def popen(argv, **kwargs):
        launched.append((argv, kwargs))
        assert kwargs["stdout"] is kwargs["stderr"] and kwargs["stderr"].name == str(refresh_job.log_path("sw"))
        assert kwargs["stderr"].mode == "ab"

    monkeypatch.setattr(subprocess, "Popen", popen)
    refresh_job.spawn("sw")
    refresh_job.spawn("sw")
    [(argv, kwargs), again] = launched
    assert again[0] == argv
    assert argv == [sys.executable, "-m", "scripts.swarm.refresh_job", "sw"]
    assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["start_new_session"] is True
    assert set(kwargs) == {"stdin", "stdout", "stderr", "start_new_session"}
    assert refresh_job.log_path("sw").parent.is_dir()


def test_now_ms_is_the_wall_clock_in_milliseconds(monkeypatch):
    monkeypatch.setattr(refresh_job.time, "time", lambda: 12.3456)
    assert refresh_job.now_ms() == 12345


def test_main_runs_the_job_for_its_swarm_and_prints_each_action(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger, seen = Ledger(), []
    monkeypatch.setattr(refresh_job, "connect", lambda: store)
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(ledger))
    monkeypatch.setattr(refresh_job, "now_ms", lambda: 7)
    monkeypatch.setattr(refresh_job, "run", lambda *args: seen.append(args) or ["one", "two"])
    assert refresh_job.main(["sw"]) == 0
    assert seen == [(store, "sw", ledger, 7)]
    assert capsys.readouterr().out == "sw: one\nsw: two\n"


def test_main_prints_nothing_when_another_job_holds_the_lock(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(refresh_job, "connect", lambda: store)
    monkeypatch.setattr(ledger_client, "LedgerClient", Ledger)
    monkeypatch.setattr(refresh_job, "run", lambda *args: None)
    assert refresh_job.main(["sw"]) == 0
    assert capsys.readouterr().out == ""


HUNG_JOB = """
import re

from scripts.ci_budget import defects, flakes
from scripts.swarm import ci_speed, commands, grafana_alerts, langfuse, lease, ledger_client, queue_priority, refresh_job
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.store_double import StoreDouble


class Ledger:
    def state(self, slug):
        return {"tasks": []}


def never_returns(*args):
    re.search("(a+)+$", "a" * 64 + "b")


store = RedisStore(StoreDouble())
store.create(SwarmConfig("sw", "/repo", 2, 1, repo_origin="github.com/o/r"))
commands.hive_id = lambda: "home"
lease.acquire(store, "sw", "home")
for module in (queue_priority, ci_speed, flakes, langfuse, grafana_alerts):
    module.refresh = lambda *args: []
defects.refresh = never_returns
ledger_client.LedgerClient = Ledger
refresh_job.connect = lambda: store
refresh_job.LIMIT_S = 3
refresh_job.main(["sw"])
"""


@pytest.mark.feature("refresh-job-ends-itself")
def test_a_job_with_a_step_that_never_returns_ends_itself_and_logs_the_step_and_its_stack() -> None:
    job = subprocess.run(
        [sys.executable, "-c", HUNG_JOB],
        cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert job.returncode == 1, job.stderr
    before, timeout, stack = job.stderr.partition("Timeout (0:00:03)!\n")
    assert timeout, job.stderr
    assert before.splitlines()[-1] == "sw: step defects started"
    assert "in never_returns\n" in stack


@pytest.mark.feature("refresh-job-ends-itself")
def test_main_arms_its_end_inside_the_lock_time_before_it_connects_and_disarms_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import faulthandler

    calls: list[tuple[str, object]] = []

    def unreachable() -> None:
        calls.append(("connect", None))
        raise RuntimeError("the store is gone")

    monkeypatch.setattr(
        faulthandler, "dump_traceback_later", lambda *args, **kwargs: calls.append(("arm", (args, kwargs)))
    )
    monkeypatch.setattr(faulthandler, "cancel_dump_traceback_later", lambda: calls.append(("disarm", None)))
    monkeypatch.setattr(refresh_job, "connect", unreachable)
    with pytest.raises(RuntimeError, match="^the store is gone$"):
        refresh_job.main(["sw"])
    assert calls == [("arm", ((840,), {"exit": True, "file": 2})), ("connect", None), ("disarm", None)]
    assert refresh_job.LIMIT_S * 1000 < refresh_job.LOCK_MS


@pytest.mark.feature("refresh-job-ends-itself")
def test_refresh_startup_diagnostic() -> None:
    source = HUNG_JOB.replace('re.search("(a+)+$", "a" * 64 + "b")', 'raise RuntimeError("reached defects")')
    source = source.replace("refresh_job.LIMIT_S = 3", "refresh_job.LIMIT_S = 120")
    code = "import cProfile; cProfile.run(" + repr(source) + ", sort='cumulative')"
    job = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    raise AssertionError(f"DIAGNOSTIC {job.stderr}\n{job.stdout[:12000]}")
