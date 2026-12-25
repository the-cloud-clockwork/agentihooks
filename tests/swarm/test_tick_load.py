"""Simulated tick load under a virtual clock, held to a pass budget that only shrinks."""

import importlib
import inspect
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import cli, tick_report, timing
from scripts.swarm.lease import STALE
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
from tests.swarm.test_delivery import FakeHerdr
from tests.swarm.test_tick import FakeLedger, FakeRuntime
from tests.swarm.tick_scenarios.test_characterisation import BASE_MS, github_reply
from tests.tick.head_base import head_base

tick_module = importlib.import_module("scripts.swarm.tick")
ROOT = Path(__file__).resolve().parents[2]
BUDGET = Path(__file__).with_name("tick_scenarios") / "load_budget.json"
INITIAL_BUDGET_S = 384.0
SLOWDOWN_S = 300.0
AGENTS = {"eng": 10, "ci": 5}
TASKS = 900
LATENCY_S = {"ledger": 2.0, "runtime": 1.0, "redis": 0.01}


class VirtualClock:
    """Seconds that pass only when a collaborator call is charged."""

    def __init__(self) -> None:
        self.seconds = 0.0
        self.calls: Counter[str] = Counter()
        self._lock = threading.Lock()

    def charge(self, surface: str, seconds: float) -> None:
        with self._lock:
            self.seconds += seconds
            self.calls[surface] += 1

    def now(self) -> float:
        with self._lock:
            return self.seconds

    def reset(self) -> None:
        with self._lock:
            self.seconds = 0.0
            self.calls.clear()


class VirtualTime:
    """A time module whose clocks read the virtual clock."""

    def __init__(self, clock: VirtualClock) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.now()

    def perf_counter(self) -> float:
        return self._clock.now()

    def time(self) -> float:
        return BASE_MS / 1000 + self._clock.now()

    def time_ns(self) -> int:
        return BASE_MS * 1_000_000 + int(self._clock.now() * 1_000_000_000)

    def sleep(self, seconds: float) -> None:
        self._clock.charge("sleep", seconds)

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class SlowClient:
    """A Redis client whose every command costs the Redis latency on the virtual clock."""

    def __init__(self, client: Any, clock: VirtualClock) -> None:
        self._client = client
        self._clock = clock

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._client, name)
        if not callable(value):
            return value

        def charged(*args: Any, **kwargs: Any) -> Any:
            self._clock.charge("redis", LATENCY_S["redis"])
            return value(*args, **kwargs)

        return charged


def slow_methods(target: Any, surface: str, clock: VirtualClock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Charge every public method of target the latency of its surface."""
    for name, method in inspect.getmembers(target, inspect.ismethod):
        if name.startswith("_"):
            continue

        def charged(*args: Any, _method: Callable[..., Any] = method, **kwargs: Any) -> Any:
            clock.charge(surface, LATENCY_S[surface])
            return _method(*args, **kwargs)

        monkeypatch.setattr(target, name, charged)


def populate(store: RedisStore) -> tuple[FakeLedger, FakeRuntime]:
    """Fifteen working agents on their claimed tasks among nine hundred ledger tasks."""
    rows = [{"id": f"t{number}", "lane": "eng" if number % 3 else "ci"} for number in range(1, TASKS + 1)]
    ledger, runtime = FakeLedger(rows), FakeRuntime()
    pending = {lane: [row["id"] for row in rows if row["lane"] == lane] for lane in AGENTS}
    number = 0
    for lane, count in AGENTS.items():
        kind = "engineer" if lane == "eng" else "ci"
        for task in pending[lane][:count]:
            number += 1
            name = f"{kind}@a1b2c3-{number:04d}"
            started = BASE_MS - tick_module.STARTUP_GRACE_MS - 1
            store.put_agent("sw", AgentRecord(name, lane, task, f"w1:p{number}", started_at=started))
            ledger.rows[task].update(state="claimed", claimed_by=name)
            runtime.live.add(name)
    return ledger, runtime


def load(monkeypatch: pytest.MonkeyPatch, slowdown_s: float = 0.0) -> dict[str, Any]:
    """Run one fenced tick pass under the virtual clock and return its tick report."""
    from scripts.swarm import commands, delivery, incidents, reboot
    from scripts.swarm.health import merge_stall
    from tests.store_double import StoreDouble

    clock = VirtualClock()
    virtual = VirtualTime(clock)
    monkeypatch.setattr(merge_stall, "request", github_reply)
    monkeypatch.setattr(commands, "hive_id", lambda: "fixture-hive")
    monkeypatch.setattr(incidents.socket, "gethostname", lambda: "fixture-host")
    monkeypatch.setattr(reboot, "boot_id", lambda: "00000000-0000-0000-0000-000000000001")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES", "0")
    monkeypatch.setenv("AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES", "0")
    monkeypatch.setattr(time, "time", virtual.time)
    monkeypatch.setattr(timing, "time", virtual)
    monkeypatch.setattr(tick_module, "time", virtual)
    monkeypatch.setattr(cli, "now_ms", lambda: BASE_MS + int(clock.now() * 1000))
    client = StoreDouble()
    store = RedisStore(SlowClient(client, clock))
    store.create(SwarmConfig("sw", "/repo", max_eng=AGENTS["eng"], max_ci=AGENTS["ci"]))
    ledger, runtime = populate(store)
    slow_methods(ledger, "ledger", clock, monkeypatch)
    slow_methods(runtime, "runtime", clock, monkeypatch)
    clock.reset()
    migrate = delivery.migrate_outbox

    def stepped(*args: Any, **kwargs: Any) -> Any:
        clock.charge("planted", slowdown_s)
        return migrate(*args, **kwargs)

    monkeypatch.setattr(delivery, "migrate_outbox", stepped)
    try:
        outcome: Any = cli.run_tick(store, "sw", ledger, runtime, FakeHerdr({}))
    except SwarmError as exc:
        outcome = str(exc)
    report = tick_report.read(store, "sw", 1)
    workers = [agent for agent in store.agents("sw") if agent.lane != MASTER]
    report.update(outcome=outcome, calls=dict(clock.calls), agents=len(workers), tasks=len(ledger.rows))
    print("TICK_LOAD=" + json.dumps(report, sort_keys=True, default=str))
    return report


def budget() -> float:
    """The pass budget this revision holds."""
    return float(json.loads(BUDGET.read_text())["pass_budget_s"])


def base_revision() -> str:
    """Where HEAD left the integration branch when that resolves, else the base commit a CI lab lease names, else where
    HEAD left dev after a fetch."""
    resolved = subprocess.run(["git", "rev-parse", "--verify", "origin/dev"], cwd=ROOT, capture_output=True, text=True)
    if resolved.returncode == 0:
        return head_base(ROOT)
    if leased := os.environ.get("CI_LAB_BASE"):
        return leased
    fetched = subprocess.run(
        ["git", "fetch", "--no-tags", "--depth=1", "origin", "+refs/heads/dev:refs/remotes/origin/dev"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert fetched.returncode == 0, f"origin/dev does not resolve and fetching dev failed: {fetched.stderr}"
    return head_base(ROOT)


def base_budget() -> float:
    """The pass budget the base revision holds, the initial budget before it holds one."""
    base, relative = base_revision(), BUDGET.relative_to(ROOT).as_posix()
    listed = subprocess.run(
        ["git", "ls-tree", "--name-only", base, relative], cwd=ROOT, capture_output=True, text=True, check=True
    )
    if not listed.stdout.strip():
        return INITIAL_BUDGET_S
    shown = subprocess.run(["git", "show", f"{base}:{relative}"], cwd=ROOT, capture_output=True, text=True, check=True)
    return float(json.loads(shown.stdout)["pass_budget_s"])


def check_budget(current: float, base: float) -> None:
    """Refuse a budget above its base or above the initial budget."""
    ceiling = min(base, INITIAL_BUDGET_S)
    assert current <= ceiling, f"pass budget {current}s rises above {ceiling}s; a pull request may only lower it"


@pytest.mark.feature("swarm-tick-pass-budget")
def test_simulated_load_pass_fits_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    report = load(monkeypatch)
    assert (report["agents"], report["tasks"], report["pass_count"]) == (15, TASKS, 1)
    assert isinstance(report["outcome"], list), report["outcome"]
    assert report["pass_p95_s"] <= budget(), f"simulated pass {report['pass_p95_s']}s exceeds {budget()}s"


@pytest.mark.feature("swarm-tick-pass-budget")
def test_a_step_made_300_seconds_slower_breaks_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    baseline = load(monkeypatch)["pass_p95_s"]
    report = load(monkeypatch, SLOWDOWN_S)
    assert report["calls"]["planted"] == 1
    assert baseline <= budget() < report["pass_p95_s"]
    assert budget() - baseline < SLOWDOWN_S
    assert report["outcome"] == STALE


@pytest.mark.feature("swarm-tick-pass-budget")
def test_the_budget_only_shrinks_against_its_base() -> None:
    check_budget(budget(), base_budget())


@pytest.mark.feature("swarm-tick-pass-budget")
def test_the_base_budget_fetches_dev_when_origin_dev_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    relative = BUDGET.relative_to(ROOT).as_posix()
    answers = {
        "rev-parse": (128, "", "fatal: Needed a single revision"),
        "fetch": (0, "", ""),
        "merge-base": (0, "b" * 40, ""),
        "ls-tree": (0, f"{relative}\n", ""),
        "show": (0, json.dumps({"pass_budget_s": 123.5}), ""),
    }

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        code, out, err = answers[args[1]]
        return subprocess.CompletedProcess(args, code, out, err)

    monkeypatch.delenv("CI_LAB_BASE", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    assert base_budget() == 123.5
    assert ["git", "fetch", "--no-tags", "--depth=1", "origin", "+refs/heads/dev:refs/remotes/origin/dev"] in calls
    answers["fetch"] = (128, "", "fatal: unable to access origin")
    with pytest.raises(AssertionError, match="fetching dev failed: fatal: unable to access origin"):
        base_budget()


@pytest.mark.feature("swarm-tick-pass-budget")
def test_a_lab_tree_with_no_origin_holds_the_budget_to_the_commit_its_lease_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def git(*args: str) -> str:
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
        return subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()

    held = tmp_path / BUDGET.name
    git("init", "-q")
    for seconds in (123.5, 124.0):
        held.write_text(json.dumps({"pass_budget_s": seconds}))
        git("add", held.name)
        git("commit", "-q", "-m", f"budget {seconds}")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "BUDGET", held)
    monkeypatch.setenv("CI_LAB_BASE", git("rev-parse", "HEAD~1"))
    assert base_budget() == 123.5
    with pytest.raises(AssertionError, match="pass budget 124.0s rises above 123.5s"):
        check_budget(budget(), base_budget())
    git("update-ref", "refs/remotes/origin/dev", "HEAD")
    assert base_budget() == 124.0


@pytest.mark.feature("swarm-tick-pass-budget")
@pytest.mark.parametrize("shared", [True, False], ids=["common base", "no common commit"])
def test_a_budget_lowered_on_dev_after_the_head_left_it_is_not_the_heads_base(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared: bool
) -> None:
    def git(*args: str) -> None:
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
        subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True)

    def commit(seconds: float) -> None:
        held.write_text(json.dumps({"pass_budget_s": seconds}))
        git("add", held.name)
        git("commit", "-q", "--allow-empty", "-m", f"budget {seconds}")

    held = tmp_path / BUDGET.name
    git("init", "-q", "-b", "head")
    commit(124.0)
    git("checkout", "-q", *(["-b", "dev"] if shared else ["--orphan", "dev"]))
    commit(100.0)
    git("update-ref", "refs/remotes/origin/dev", "dev")
    git("checkout", "-q", "head")
    commit(124.0)
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "BUDGET", held)
    assert base_budget() == 124.0
    check_budget(budget(), base_budget())


@pytest.mark.feature("swarm-tick-pass-budget")
@pytest.mark.parametrize(("current", "base"), [(385.0, 384.0), (300.0, 299.5), (400.0, 500.0)])
def test_a_raised_budget_is_refused(current: float, base: float) -> None:
    with pytest.raises(AssertionError, match="may only lower it"):
        check_budget(current, base)


@pytest.mark.feature("swarm-tick-pass-budget")
@pytest.mark.parametrize(("current", "base"), [(384.0, 384.0), (200.0, 384.0), (299.5, 300.0)])
def test_an_equal_or_lower_budget_is_accepted(current: float, base: float) -> None:
    check_budget(current, base)
