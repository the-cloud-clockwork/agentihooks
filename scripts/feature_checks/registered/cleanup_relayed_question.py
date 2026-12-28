from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, Mock

from scripts.inbox.relay import RELAYED
from scripts.inbox.store import InboxStore
from scripts.swarm import automated_gc


def check() -> bool:
    worlds = list[InboxStore]()
    for state, reason in (("cancelled", RELAYED), ("read", "")):
        pipe = MagicMock()
        pipe.__enter__.return_value = pipe
        pipe.execute.return_value = [["question", "swarm", automated_gc.TEXT, state, reason, ""]]
        client = Mock()
        client.pipeline.return_value = pipe
        worlds.append(cast(InboxStore, SimpleNamespace(redis=client, key=Mock(return_value="question"))))
    inbox = cast(InboxStore, Mock(worlds=Mock(return_value=worlds)))
    held, item = automated_gc._questions(inbox, [{"request": "question"}])["question"]
    return held is worlds[1] and item is not None and item.state == "read" and item.reason == ""
