"""Live check that the reap keeps an agent that took its task over while the pass ran, judged on a row that still names
the stopped holder, and ends one whose claim went to another, asked of the installed code over a stand in store."""

from typing import Any
from unittest.mock import Mock, patch

from scripts.hive import execution_stop
from scripts.hub import reconciler
from scripts.swarm import naming
from scripts.swarm.store import AgentRecord
from scripts.tick.steps import agents

SLUG, TASK = "probe", "task"
NOW = 1_800_000_000_000
FORMER, FRESH = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))


def _ended(judge: str, holder: str) -> bool:
    """Whether ``judge`` ends the fresh agent on a row naming the former one while the store names ``holder``."""
    steps: Any = agents
    agent = AgentRecord(FRESH, "eng", TASK, state="starting", started_at=NOW, hive="check-hive")
    ended: list[str] = []

    def retire(*_given: Any) -> list[str]:
        ended.append("retired")
        return []

    def stop(*_given: Any, **_named: Any) -> str:
        ended.append("stopped")
        return execution_stop.SENT

    def nothing(*_given: Any) -> list[str]:
        return []

    store = Mock()
    store.claimant.return_value = holder
    rows = {TASK: {"state": "claimed", "claimed_by": FORMER}}
    judging = steps._Reaping(SLUG, store, Mock(), Mock(), rows, set[str](), NOW)
    with (
        patch.object(steps.operator_grace, "due", return_value=agent),
        patch.object(steps.tick, "_remote_gone_reason", nothing),
        patch.object(steps.tick, "_watch_remote", nothing),
        patch.object(steps.tick, "_retire_ended", retire),
        patch.object(reconciler, "stop_admitted", stop),
    ):
        getattr(steps, judge)(judging, agent)
    return bool(ended)


def kept() -> bool:
    """Whether both paths of the reap keep the agent the store names and end the one it does not."""
    judges = ("_reap_agent", "_reap_admitted")
    return all(_ended(judge, FORMER) and not _ended(judge, FRESH) for judge in judges)
