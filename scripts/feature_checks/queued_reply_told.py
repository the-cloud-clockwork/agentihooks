"""Live check that the installed replay of a queued reply knows one that landed on another hive as delivered, waits for a
message the store does not know, and then gives the text to the reader it names or tells the sender."""

import os
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, NoReturn, cast
from unittest.mock import MagicMock, Mock, patch

ME, READER, ASKED, ANSWER, TEXT = "engineer@probe", "master@probe", "asked", "answer", "the lost text"
TRIES = 3


def _known_as_landed() -> bool:
    """Whether a reply that only the store of another hive holds is found there when its send is refused as a second."""
    from scripts.hive import hive_state, scope
    from scripts.inbox.store import DuplicateItem, Gone, InboxStore, Item

    held = {
        ("", ASKED): Item(ASKED, READER, ME, "which way", "read", 1, 1),
        ("away", ANSWER): Item(ANSWER, ME, READER, TEXT, "pending", 1, 1, ref=ASKED),
    }

    def get(self: InboxStore, item_id: str) -> Item:
        if found := held.get((self.world, item_id)):
            return found
        raise Gone(f"no message {item_id}")

    def to_asker(self: InboxStore, item: Item) -> tuple[InboxStore, str]:
        return self, item.sender

    with (
        patch.object(scope, "member", return_value=""),
        patch.object(hive_state, "index", return_value=["away"]),
        patch.multiple(
            InboxStore,
            get=get,
            send=Mock(side_effect=DuplicateItem(ANSWER)),
            acts_for=Mock(return_value=True),
            front_door_of=Mock(return_value=("", False)),
            entry_of=Mock(return_value=""),
            _to_asker=to_asker,
            _reply_slot=Mock(return_value=ANSWER),
            _close_reply=Mock(),
        ),
    ):
        store = InboxStore(MagicMock())
        store.names = MagicMock(resolve=str)
        try:
            return store.reply(ASKED, ME, TEXT, answer_id=ANSWER).id == ANSWER
        except Gone:
            return False


def _ends(to: str) -> list[tuple[int, str, str]]:
    """The try, the address and the text of each message that leaves the queue for a reply whose message never comes."""
    from hooks import config
    from scripts.inbox import cli, outbox
    from scripts.inbox.store import Gone

    sent: list[tuple[int, str, str]] = []
    turn = [0]

    def apply(store: object, entry: dict[str, Any]) -> None:
        if entry["op"] != "send":
            raise Gone(f"no message {ASKED}")
        sent.append((turn[0], entry["args"]["address"], entry["args"]["text"]))

    def tell(sender: str, address: str, text: str, item_id: str) -> None:
        sent.append((turn[0], address, text))

    def nowhere(item_id: str) -> NoReturn:
        raise Gone(f"no message {item_id}")

    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(cli, "apply", apply),
        patch.object(outbox, "MISSING_APART_S", 0),
        patch.dict(os.environ, {outbox.MISSING_ENV: str(TRIES)}),
        redirect_stderr(StringIO()),
    ):
        args = {"id": ASKED, "text": TEXT, "fyi": False, "to": to}
        cast(Any, outbox).append(outbox.record("reply", ME, args, item=ANSWER))
        for turn[0] in range(1, TRIES + 2):
            outbox.flush(SimpleNamespace(send=tell, locate_anywhere=nowhere))
    return sent


def told() -> bool:
    """Whether a landed reply is known, and a lost one leaves the queue once, on its last try, for the right end."""
    if not _known_as_landed():
        return False
    ends = [(_ends(to), address) for to, address in ((READER, READER), ("", ME))]
    return all([(at, to) for at, to, _ in sent] == [(TRIES, address)] and TEXT in sent[0][2] for sent, address in ends)
