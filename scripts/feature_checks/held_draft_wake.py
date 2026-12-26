"""Live check that a held draft pull request wakes its agent once, asked of the installed waits pass on a made up swarm
whose agent pushes to another repository between two passes."""

from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
URL = "https://github.com/o/r/pull/7"


def _wakes(*heads: str) -> int:
    """How many messages the agent gets over one pass per head of its green draft, each after one more push."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import fresh_proof, pr_wait, waits
    from scripts.swarm.ledger_events import PullRequest
    from scripts.swarm.store import AgentRecord

    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    redis: Any = StoreClient(lambda: records)
    store = SimpleNamespace(redis=redis, agents=Mock(return_value=[AgentRecord(AGENT, "eng", "t1")]), config=Mock())
    rows = {"t1": {"id": "t1", "pr_url": URL}}
    told: list[str] = []
    shown = [""]

    def read(url: str) -> PullRequest:
        return PullRequest("OPEN", None, 1, False, resolved=True, head=shown[-1], draft=True)

    def send(sender: str, address: str, text: str) -> None:
        told.append(text)

    def green(target: str, head: str) -> bool:
        return True

    with patch.object(waits, "required_green", green):
        for turn, head in enumerate(heads, 1):
            shown.append(head)
            pr_wait.mark(redis, SLUG, AGENT, turn, "o/other", "proof", "")
            waits.end_pass(store, SLUG, rows, SimpleNamespace(send=send), read, turn * 3_600_000, read)
    return len(told)


def once() -> bool:
    """Whether an unchanged draft wakes its agent once and a new head wakes it again."""
    with redirect_stderr(StringIO()):
        return (_wakes("first", "first"), _wakes("first", "second")) == (1, 2)
