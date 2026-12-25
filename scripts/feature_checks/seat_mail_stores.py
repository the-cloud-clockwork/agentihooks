"""Live check that the list of another seat's messages reads every store that can hold them and names them, asked of the
installed list command on a made up hive whose own store holds only the copy that was passed on."""

import io
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, cast
from unittest.mock import MagicMock, patch

SEAT = "ci-1@probe"
OPEN = "probe\tpending\tsender\tcontract\n"
NAMED = f"messages of {SEAT} read from: the main store, hive placed, hive own"
REFUSED = f"agentihooks msg: this login may not read the messages of {SEAT}, so none are listed"


def _listed(refused: str = "") -> tuple[int, str, list[str]]:
    """The exit code, the messages and the error lines of the list, where the store of hive ``refused`` may not be
    read."""
    from scripts.hive import scope
    from scripts.inbox import cli, links
    from scripts.inbox.relay import RELAYED
    from scripts.inbox.store import InboxStore, Item
    from scripts.storage.errors import NotPermitted

    held = {
        "": [Item("probe", "sender", SEAT, "contract", "pending", 1, 1)],
        "own": [Item("probe", "sender", SEAT, "contract", "cancelled", 1, 1, reason=RELAYED)],
    }

    def mailbox(self: InboxStore, address: str) -> list[Item]:
        if refused and self.world == refused:
            raise NotPermitted("probe")
        return held.get(self.world, [])

    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(scope, "member", return_value="own"),
        patch.object(scope, "placement", return_value="placed"),
        patch.object(InboxStore, "_receiver", return_value=("probe", "ci@abcdef-0001")),
        patch.object(InboxStore, "mailbox", mailbox),
        patch.object(links, "check_observe"),
        patch.object(cli, "identity", return_value="engineer@abcdef-0001"),
        patch.object(cli, "connect", side_effect=lambda: InboxStore(MagicMock())),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = cast(Any, cli).main(["inbox", "--of", SEAT])
    return code, out.getvalue(), err.getvalue().splitlines()


def named() -> bool:
    """Whether the list shows the passed on message open and names the stores, and shows no message but one line when
    one store may not be read."""
    code, messages, lines = _listed()
    refused, none, answer = _listed("placed")
    return (code, messages, NAMED in lines) == (0, OPEN, True) and (refused, none, REFUSED in answer) == (1, "", True)
