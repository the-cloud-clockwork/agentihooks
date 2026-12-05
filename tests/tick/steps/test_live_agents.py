"""The live agents tick step stores the pass live agent set right after page relay, so overrun pass and master loop
run when the tick lane end cuts stall watch."""

from collections.abc import Callable
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.tick import engine, pool, registry
from scripts.tick.step import Context, Result
from scripts.tick.steps import DeclaredBox, declared_keys, pass_domains
from tests.tick.test_pool import Step, context

GRAPH = ("page relay", "live agents", "tick view", "stall watch", "overrun pass", "master loop")


def _registered() -> dict[str, Any]:
    return {step.name: step for step in registry.steps()}


def _graph(release: Event, ran: list[str]) -> tuple[Step, ...]:
    registered = _registered()

    def action(name: str) -> Callable[[Context], Result]:
        def run(ctx: Context) -> Result:
            if name == "stall watch":
                release.wait(30.0)
            ran.append(name)
            return Result()

        return run

    return tuple(
        Step(name, action(name), registered[name].needs & frozenset(GRAPH), budget_s=10.0)
        for name in GRAPH
        if name in registered
    )


@pytest.mark.feature("tick-live-set-step")
def test_overrun_pass_and_master_loop_run_when_the_lane_end_cuts_stall_watch() -> None:
    """A pass whose stall watch still runs at the tick lane end stops waiting on stall watch, and overrun pass and
    master loop, built with the needs they are registered with, run on the live set before that end."""
    release = Event()
    ran: list[str] = []
    try:
        with pool.running(workers=6, critical_s=1.0, slow_s=1.0):
            records = engine.run_graph(_graph(release, ran), context())
        outcomes = {row.name: row.outcome for row in records}
        assert [row.lost for row in records if row.name == "stall watch"] == [True]
        assert (outcomes.get("overrun pass"), outcomes.get("master loop")) == (engine.OK, engine.OK)
        assert {"live agents", "overrun pass", "master loop"} <= set(ran)
    finally:
        release.set()
        worker = engine._RUNNING.get((None, "stall watch"))
        if worker is not None:
            worker.join(30.0)


@pytest.mark.feature("tick-live-set-step")
def test_live_agents() -> None:
    """The live agents step registers in group wrapper relay on the tick lane after page relay, reading the agents and
    writing the live set; overrun pass, master loop and stall watch need it and none of them needs stall watch."""
    registered = _registered()
    found = registered.get("live agents")
    assert found is not None
    assert (found.group, found.lane, found.feature, found.effects, found.interval_s) == (
        "wrapper relay",
        "tick",
        "tick-live-set-step",
        frozenset(),
        60,
    )
    assert (found.needs, found.reads) == (frozenset({"page relay"}), pass_domains("agents"))
    needing = {
        name for name in ("overrun pass", "master loop", "stall watch") if "live agents" in registered[name].needs
    }
    assert needing == {"overrun pass", "master loop", "stall watch"}
    assert not {name for name in ("overrun pass", "master loop") if "stall watch" in registered[name].needs}


@pytest.mark.feature("tick-live-set-step")
def test_live_agents_is_the_only_writer_of_the_live_set() -> None:
    """Only the live agents step writes the live set the stall, overrun and master loop steps read."""
    assert {step.name for step in registry.steps() if pass_domains("live") & step.writes} == {"live agents"}


@pytest.mark.feature("tick-live-set-step")
def test_live_agents_stores_the_runtime_live_names_and_every_agent_outside_the_local_runtime() -> None:
    """The step stores the runtime's live names and the name of each agent whose runtime backend is not local."""
    found = _registered().get("live agents")
    assert found is not None
    agents = [
        SimpleNamespace(name="engineer@local", runtime_backend="local"),
        SimpleNamespace(name="engineer@hive", runtime_backend="hive"),
    ]
    box = DeclaredBox({}, "live agents", declared_keys(found.reads | found.writes))
    state = {"box": box, "agents": agents, "runtime": SimpleNamespace(live_names=lambda: {"engineer@pane"})}
    assert found.call(None, state.__getitem__) == []
    assert box.box["live"] == {"engineer@pane", "engineer@hive"}


@pytest.mark.feature("tick-live-set-step")
def test_live_agents_lists_the_unfinished_agents_itself_when_page_relay_stored_none() -> None:
    """A page relay held or left past its budget stores no agents, so the step lists the swarm's unfinished agents
    itself, as the wrapper view hook does, and still stores the live set."""
    found = _registered().get("live agents")
    assert found is not None
    agents = [
        SimpleNamespace(name="engineer@hive", runtime_backend="hive", state="working"),
        SimpleNamespace(name="engineer@done", runtime_backend="hive", state="finished"),
    ]
    box = DeclaredBox({}, "live agents", declared_keys(found.reads | found.writes))
    state = {
        "box": box,
        "slug": "sw",
        "store": SimpleNamespace(agents=lambda slug: agents if slug == "sw" else []),
        "runtime": SimpleNamespace(live_names=lambda: {"engineer@pane"}),
    }
    assert found.call(None, state.get) == []
    assert box.box == {"live": {"engineer@pane", "engineer@hive"}}
