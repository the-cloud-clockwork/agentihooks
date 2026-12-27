"""Live check that a wait on the checks of one pull request ends only with that one, asked of the installed waits pass on
a made up swarm whose agent pushed while the pull request of its task is green."""

from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
OWN = "https://github.com/o/r/pull/7"
NAMED = "https://github.com/o/r/pull/8"


def _told() -> list[list[str]]:
    """The messages the agent has after one pass with the pull request it named pending, then after one with it
    green."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import fresh_proof, idle, pr_wait, waits
    from scripts.swarm.ledger_events import PullRequest
    from scripts.swarm.store import AgentRecord

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    store = SimpleNamespace(redis=redis, agents=Mock(return_value=[AgentRecord(AGENT, "eng", "t1")]), config=Mock())
    rows = {"t1": {"id": "t1", "pr_url": OWN}}
    green = {OWN}
    told: list[str] = []
    seen: list[list[str]] = []

    def read(url: str) -> PullRequest:
        return PullRequest("OPEN", None, 1, False, resolved=url in green, head="first")

    def send(sender: str, address: str, text: str) -> None:
        told.append(text.split(" has ended.")[0])

    def required(target: str, head: str) -> bool:
        return True

    on = {"kind": "checks", "target": NAMED, "head": "first"}
    cast(Any, idle).declare_wait(redis, SLUG, AGENT, waits.CHECKED_MINUTES * 60_000, "the named one", 1, on)
    pr_wait.mark(redis, SLUG, AGENT, 1, "o/other", "proof", "")
    with patch.object(waits, "required_green", required):
        for now in (60_000, 120_000):
            waits.end_pass(store, SLUG, rows, SimpleNamespace(send=send), read, now, read)
            seen.append([*told])
            green.add(NAMED)
    return seen


def kept() -> bool:
    """Whether the wait holds while only the pull request of the task is green and ends with the one it names."""
    with redirect_stderr(StringIO()):
        return _told() == [[], [f"Your wait on checks on {NAMED}, now green"]]
