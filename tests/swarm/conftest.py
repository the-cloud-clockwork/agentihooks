from collections.abc import Callable

import pytest

from hooks.classifier import Answer, ClassifierUnavailable, DecisionResult
from scripts.gates import intent
from scripts.swarm import (
    cli,
    host_budget,
    model_pick,
    priority_sweep,
    profile_choice,
    runtime,
    trace_plan,
)
from scripts.tick import engine
from scripts.tick.deadline import Deadline


@pytest.fixture(autouse=True)
def isolate_classifier(monkeypatch):
    def unavailable(*args, **kwargs):
        raise ClassifierUnavailable("classifier disabled in unit tests")

    def engineer(*args, **kwargs):
        return DecisionResult({"responsibility": Answer("choice", choice="engineer", confidence=1.0)}, "unit-test")

    monkeypatch.setattr(model_pick, "decide", unavailable)
    monkeypatch.setattr(profile_choice, "decide", engineer)
    monkeypatch.setattr(profile_choice, "installed", lambda name: True)
    monkeypatch.setattr(trace_plan, "decide", unavailable)
    monkeypatch.setattr(priority_sweep, "decide", unavailable)
    monkeypatch.setattr(priority_sweep.ledger_events, "view", lambda url: None)
    monkeypatch.setattr(priority_sweep.ledger_events, "views", lambda urls, cache=None, ttl=None: {})
    monkeypatch.setattr(intent, "decide", unavailable)
    monkeypatch.setattr(intent, "stamp_body", lambda url, doc, task, run=None: False)
    monkeypatch.setattr(intent, "pr_view", lambda url, run=None: None)
    monkeypatch.setattr(intent, "pr_head", lambda url, run=None: None)


@pytest.fixture(autouse=True)
def roomy_host(monkeypatch, request):
    sample = host_budget.HostSample(load1=0.5, cpus=8, available_mb=64_000, agents=2)
    monkeypatch.setattr(runtime.HerdrRuntime, "host", lambda self: sample)
    if request.module.__name__.rpartition(".")[2] != "test_host_budget":
        monkeypatch.setattr(host_budget, "read_host", lambda: sample)


@pytest.fixture(autouse=True)
def below_the_blocker_gate(monkeypatch, request):
    if request.module.__name__.rpartition(".")[2] != "test_block_gate":
        monkeypatch.setattr(cli, "_block_refusal", lambda store, slug, task: "")


@pytest.fixture(autouse=True)
def every_step_due(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Run every step on each pass of a frozen clock, except where the characterisation scenarios test intervals and
    where the registered fresh session checks play the real engine."""
    if request.module.__name__.rpartition(".")[2] not in {"test_characterisation", "test_fresh_proof"}:
        monkeypatch.setattr(engine, "resting", lambda ordered, cadence: frozenset())


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """Task scratch folders for swarm sw under a stand-in scratchpad: each task id maps to its resolved folder."""
    from scripts.swarm import reaper

    root = tmp_path / "scratchpad"
    monkeypatch.setattr(reaper, "SCRATCH", root)

    def home(task):
        path = root / "repo" / f"sw-{task}"
        path.mkdir(parents=True, exist_ok=True)
        return [path.resolve()]

    return home


@pytest.fixture(autouse=True)
def unchecked_launches(request, monkeypatch):
    from scripts.swarm import launch_check

    if not getattr(request.module, "LAUNCH_CHECKED", False):
        monkeypatch.setattr(launch_check, "begin", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def confirmed_required_checks(monkeypatch):
    from scripts.swarm import waits

    monkeypatch.setattr(waits, "required_green", lambda target, head: True)


@pytest.fixture(autouse=True)
def bounded_fencing_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fencing

    original = fencing.uniform

    def bounded_uniform(low: float, high: float) -> float:
        assert low == 0.001
        assert high == 0.032
        return original(low, high)

    monkeypatch.setattr(fencing, "uniform", bounded_uniform)


@pytest.fixture
def frozen_deadlines(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default the clock of every Deadline.after in the test to zero, so a deadline reads its seconds."""
    original = Deadline.after

    def after(seconds: float, *, clock: Callable[[], float] = lambda: 0.0) -> Deadline:
        return original(seconds, clock=clock)

    monkeypatch.setattr(Deadline, "after", after)
