"""Live check that the quiet flag knows an agent that keeps working and goes the moment a wait is declared, played by the
installed code over records held in memory and a made up home."""

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG, AGENT, TASK = "probe", "engineer@abcdef-0001", "t1"
MINUTE_MS = 60_000


def _key(*parts: str) -> str:
    """The store key of a swarm's record."""
    return ":".join(parts)


@contextmanager
def _home() -> Generator[None]:
    """A made up home for the hook's state, the gate files and the work folder."""
    from hooks import config
    from scripts.swarm_ledger import ledger_workspace

    log: Any = import_module("scripts.gates.log")
    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(config, "AGENTIHOOKS_HOME", Path(root)),
        patch.object(log, "swarm_home", return_value=Path(root) / "swarm"),
        patch.object(ledger_workspace, "folder", return_value=Path(root) / "work"),
    ):
        yield


def _flags() -> list[bool]:
    """Whether the agent stands flagged after forty silent minutes, after two new results, after thirty more silent
    minutes and right after it declared a wait."""
    from hooks.context import swarm_heartbeat
    from scripts.gates import quiet
    from scripts.gates.progress import Progress
    from scripts.gates.verdicts import Verdicts
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import fresh_proof, idle
    from scripts.swarm.store import AgentRecord

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    began: int = records.now_ms()
    agent = AgentRecord(AGENT, "eng", TASK, started_at=began)
    store = SimpleNamespace(redis=redis, agents=Mock(return_value=[agent]), key=_key)
    rows = {TASK: {"id": TASK, "state": "claimed", "claimed_by": AGENT}}
    env = {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": AGENT, "AGENTIHOOKS_SWARM_TASK": TASK}

    def ran(minute: int) -> None:
        call = {"tool_name": "Bash", "tool_input": {"command": f"step {minute}"}, "tool_response": "x" * minute}
        swarm_heartbeat.worked(call, env, redis, began + minute * MINUTE_MS)

    def standing() -> bool:
        copies: Any = Verdicts(SLUG, quiet.NAME)
        return bool(Progress(redis, SLUG).read(AGENT).quiet) or copies.path(AGENT).exists()

    def passed(minute: int) -> bool:
        quiet.quiet_pass(store, SLUG, rows, began + minute * MINUTE_MS)
        return standing()

    seen = [passed(40)]
    ran(41)
    ran(42)
    seen += [passed(43), passed(72)]
    cast(Any, idle).declare_wait(redis, SLUG, AGENT, began + 90 * MINUTE_MS, "a build", began + 73 * MINUTE_MS)
    return [*seen, standing()]


def known() -> bool:
    """Whether silence raises the flag, steady work takes it off and a declared wait lifts it with no pass."""
    with _home():
        return _flags() == [True, False, True, False]
