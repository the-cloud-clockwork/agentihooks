"""Live check that what a brain connector tells a swarm task's session leaves one delivery record without its text and
that its last feed read gives the feed an age, asked of the installed code in a folder of its own."""

import json
import os
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from hooks import config
from hooks.connectors import brain, discovery, lifecycle
from hooks.connectors.contract import Block
from hooks.context import doctrine_triggers, project_cache
from hooks.memory.api.ingest import Grant
from hooks.observability import consultation
from scripts.swarm_v2.keyspace import Namespace

SCOPE = Namespace("probe-installation", "probe-brain", "probe-project")
SESSION, TEXT = "probe-session", "the text of this check"
BOUND = {"purpose": "task", "task": "probe", "revision": "one", "generation": 1, "brain": SCOPE.brain}
SWARM = {"AGENTIHOOKS_SWARM": "probe", "AGENTIHOOKS_SWARM_TASK": "probe", "AGENTIHOOKS_CONNECTORS": ""}


def _installed(stack: ExitStack, root: Path) -> None:
    """The installed code with a home that names a stand-in brain connector, and every file it keeps under *root*."""
    (root / "doctrine").mkdir()
    (root / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "connectors": {brain.NAME: {"every": 1}}}))
    speaker = SimpleNamespace(every=1, refresh=Mock(return_value=[Block(TEXT)]))
    replaced: tuple[tuple[object, str, object], ...] = (
        (config, "AGENTIHOOKS_HOME", root),
        (config, "BRAIN_URL", "https://brain.invalid"),
        (discovery, "load", Mock(return_value=speaker)),
        (doctrine_triggers, "session_home", Mock(return_value=root)),
        (project_cache, "namespace", Mock(return_value=SCOPE)),
        (consultation, "runtime_namespace", Mock(return_value=SCOPE)),
        (consultation, "binding", Mock(return_value=BOUND)),
    )
    stack.enter_context(patch.dict(os.environ, SWARM))
    for target, name, value in replaced:
        stack.enter_context(patch.object(target, name, value))


def _records(root: Path) -> list[dict[str, Any]]:
    grant = Grant(SESSION, SCOPE.brain, frozenset({SCOPE.project}))
    metrics: Any = consultation.Metrics(root / "brain" / "consultation.sqlite3", SCOPE)
    return metrics.events(grant)


def counted() -> bool:
    from scripts.swarm import metrics_fleet

    with TemporaryDirectory() as folder, ExitStack() as stack:
        root = Path(folder)
        _installed(stack, root)
        told = lifecycle.tool_call({}, SESSION)
        found = _records(root)
        unread = metrics_fleet.feed_at_ms()
        brain.feed_file().parent.mkdir(parents=True)
        brain.feed_file().write_text("{}")
        aged = metrics_fleet.feed_at_ms()
    outcomes = [(row["purpose"], row["delivery"], row["retrieval"], row["pack_bytes"]) for row in found]
    recorded = outcomes == [("refresh", "delivered", "delivered", len(TEXT))] and TEXT not in json.dumps(found)
    expected = f"=== CONNECTOR: {brain.NAME} ===\n{TEXT}"
    return [text for _, text in told] == [expected] and recorded and unread == 0 < aged
