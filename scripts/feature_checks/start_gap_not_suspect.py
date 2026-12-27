"""Live check that the installed tick leaves an agent whose harness is on record and whose launch time is not yet
starting until its start limit, and marks it suspect past that limit, asked over a stand in store."""

from typing import Any
from unittest.mock import MagicMock

from scripts.swarm import naming, tick
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord

SLUG, HIVE, ADMITTED_AT = "probe", "probe-hive", 1_000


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
    store: Any = MagicMock()
    runtime: Any = MagicMock()
    runtime.observe.return_value = PaneObservation("unknown")
    tick._watch_remote(SLUG, store, MagicMock(), runtime, {}, agent, ADMITTED_AT + after_ms)
    return any(call.args[1].state == tick.SUSPECT for call in store.put_agent.call_args_list)


def spared() -> bool:
    limit = tick.STARTUP_GRACE_MS
    return [_marked(after) for after in (16_000, limit, limit + 1)] == [False, False, True]
