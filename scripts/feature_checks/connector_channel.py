from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hooks import config
from hooks.connectors import host
from hooks.connectors.contract import Block, Event
from scripts.events import state
from scripts.inbox import bus, channel_send, cli, record_bell
from scripts.inbox.store import InboxStore
from scripts.swarm import naming

NAME = "channel-check"
TEXT = "connector channel proof"


@dataclass
class ChannelConnector:
    text: str = TEXT
    every = 20

    def start(self, event: Event) -> list[Block]:
        return [Block(self.text, channel="brain")]

    refresh = start

    def prompt(self, event: Event) -> list[Block]:
        return []

    def compact(self, event: Event) -> None:
        pass

    def status(self, event: Event) -> dict[str, object]:
        return {}


def reconciled() -> bool:
    from scripts.swarm import fresh_proof

    inbox = InboxStore(fresh_proof.memory_client(), world="", keep_seat=True)
    recipient = naming.build("engineer", "abcdef", 1)
    with TemporaryDirectory() as folder:
        home = Path(folder)
        (home / "doctrine").mkdir()
        (home / "doctrine" / "index.json").write_text(json.dumps({"connectors": {NAME: {}}}))
        caller = host.Caller(home, "", folder, "codex")
        with (
            patch.dict(os.environ, {"AGENTIHOOKS_CONNECTORS": ""}),
            patch.object(config, "AGENTIHOOKS_HOME", home / "state"),
            patch.object(state, "backend", return_value="redis"),
            patch.object(host, "_loaded", return_value=ChannelConnector()),
            patch.object(cli, "connected", return_value=inbox),
            patch.object(channel_send, "receivers", return_value=([recipient], ())),
            patch.object(channel_send, "publish", wraps=channel_send.publish) as publisher,
            patch.object(bus, "publish") as sent,
            patch.object(record_bell, "publish"),
        ):
            first = host.ask(caller, "start", [NAME])
            initially = [item.text for item in inbox.mailbox(recipient)]
            silent = host.ask(caller, "prompt", [NAME])
            second = host.ask(caller, "refresh", [NAME])
            finally_ = [item.text for item in inbox.mailbox(recipient)]
            return (
                not first.faults
                and not silent.faults
                and not second.faults
                and not first.texts
                and not second.texts
                and initially == finally_ == [TEXT]
                and sent.call_count == 1
                and bool(publisher.call_args_list)
                and all(call.args[0].channel == "brain" for call in publisher.call_args_list)
            )
