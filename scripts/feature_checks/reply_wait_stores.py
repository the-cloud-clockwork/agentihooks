"""Live check that a wait on a reply finds its message in the hive's own store, the main store and the store of another
hive, asked of the installed wait command on a made up hive."""

import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
MESSAGE = "probemessage"


def _accepted(holder: str) -> bool:
    """Whether the wait is saved when only the store of ``holder``, '' for the main one, has the message."""
    from scripts.hive import hive_state, scope
    from scripts.inbox.store import Gone, InboxStore, Item
    from scripts.swarm import cli
    from scripts.swarm.store import AgentRecord, SwarmError

    command = cast(Any, cli)

    def get(self: InboxStore, item_id: str) -> Item:
        if self.world != holder:
            raise Gone(f"no message {item_id}")
        return Item(item_id, AGENT, "master@probe", "which way", "pending", 1, 1)

    args = command.build_parser().parse_args([SLUG, "wait", "--on", "reply", MESSAGE])
    with (
        patch.object(scope, "member", return_value="own"),
        patch.object(hive_state, "index", return_value=["another", "own"]),
        patch.object(InboxStore, "get", get),
        patch.object(command, "_me", return_value=AgentRecord(AGENT, "eng", "t1")),
        patch.object(command, "LedgerClient"),
        patch.object(command.prerequisite_wait, "admit"),
        patch.object(command.waits, "settle_notices"),
        patch.object(command.idle, "declare_wait") as declared,
        redirect_stdout(io.StringIO()),
    ):
        try:
            command.cmd_wait(SimpleNamespace(redis=MagicMock()), args)
        except SwarmError:
            return False
    return declared.called


def found() -> bool:
    """Whether the wait takes a message of each store and refuses one that no store holds."""
    return all(map(_accepted, ("own", "", "another"))) and not _accepted("nowhere")
