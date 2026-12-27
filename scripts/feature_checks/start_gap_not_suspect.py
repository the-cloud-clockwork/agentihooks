"""Live check that the installed tick leaves an agent whose harness is on record and whose launch time is not yet
starting until its start limit, and marks it suspect past that limit, asked over a stand in store."""

from types import SimpleNamespace
from typing import Any

from scripts.swarm import naming, tick
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord

SLUG, HIVE, ADMITTED_AT = "probe", "probe-hive", 1_000


class Store:
    """Keeps the state of every agent record written to it."""

    def __init__(self) -> None:
        self.states: list[str] = []

    def refresh(self, *claim: Any) -> None:
        return None

    def put_agent(self, slug: str, agent: AgentRecord) -> None:
        self.states.append(agent.state)


def _unanswered(_agent: AgentRecord) -> PaneObservation:
    return PaneObservation("unknown")


def _marked(after_ms: int) -> bool:
    """Whether a tick look ``after_ms`` past the admission writes the agent down as suspect."""
    agent = AgentRecord(
        naming.build("engineer", "a1b2c3", 1),
        "eng",
        "probe",
        state="starting",
        hive=HIVE,
        harness="codex",
        transport=APP_SERVER_TRANSPORT,
        started_at=ADMITTED_AT,
    )
    store = Store()
    engine: Any = tick
    engine._watch_remote(SLUG, store, None, SimpleNamespace(observe=_unanswered), {}, agent, ADMITTED_AT + after_ms)
    return tick.SUSPECT in store.states


def spared() -> bool:
    limit = tick.STARTUP_GRACE_MS
    return [_marked(after) for after in (16_000, limit, limit + 1)] == [False, False, True]
