"""Live check that the installed replay tells the sender of a refused send, close or say line once what was lost, and
that a repeated post finds its first copy on another hive."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from unittest.mock import MagicMock, Mock, patch

ME, READER, COPY, TEXT = "engineer@probe", "master@probe", "copy", "the lost text"
REFUSED = {
    "send": {"address": READER, "text": TEXT, "fyi": False},
    "close": {"kind": "done", "detail": TEXT},
    "say": {"slug": "probe", "to": "eng", "text": TEXT, "fyi": False},
}


def _sender_told(op: str) -> bool:
    """Whether a queued record of this kind that the store refuses tells its sender, under the same item id when the
    record replays again."""
    from hooks import config
    from scripts.inbox import cli, outbox
    from scripts.inbox.store import Gone, InboxError

    sent: list[tuple[str, str, str]] = []

    def refuse(store: object, entry: dict[str, Any]) -> NoReturn:
        raise InboxError("refused by the probe")

    def tell(sender: str, address: str, text: str, item_id: str) -> None:
        sent.append((address, item_id, text))

    def nowhere(item_id: str) -> NoReturn:
        raise Gone(f"no message {item_id}")

    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(cli, "apply", refuse),
        redirect_stderr(StringIO()),
    ):
        cast(Any, outbox).append(outbox.record(op, ME, REFUSED[op]))
        kept = outbox.path().read_text()
        for _ in range(2):
            outbox.path().write_text(kept)
            outbox.flush(SimpleNamespace(send=tell, locate_anywhere=nowhere))
    (address, _, text), *again = sent or [("", "", "")]
    return address == ME and again == sent[:1] and all(part in text for part in (TEXT, "refused by the probe"))


def _first_copy_found() -> bool:
    """Whether a post refused as a second one answers the copy that only the store of another hive holds."""
    from hooks import config
    from scripts.hive import hive_state, scope
    from scripts.inbox import outbox
    from scripts.inbox.store import DuplicateItem, Gone, InboxStore, Item

    def get(self: InboxStore, item_id: str) -> Item:
        if (self.world, item_id) == ("away", COPY):
            return Item(COPY, ME, READER, TEXT, "pending", 1, 1)
        raise Gone(f"no message {item_id}")

    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(scope, "member", return_value=""),
        patch.object(hive_state, "index", return_value=["away"]),
        patch.multiple(InboxStore, get=get, send=Mock(side_effect=DuplicateItem(COPY))),
    ):
        try:
            found = outbox.post(InboxStore(MagicMock()), outbox.Post(ME, READER, TEXT, item=COPY))
        except Gone:
            return False
    return found is not None and found.id == COPY


def told() -> bool:
    """Whether the sender of each refused kind is told once, and a repeated post finds its first copy."""
    return all(_sender_told(op) for op in REFUSED) and _first_copy_found()
