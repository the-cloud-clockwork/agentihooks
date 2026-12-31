from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any, cast

from hooks import state_file
from hooks.connectors.contract import START, Block, ConnectorError
from scripts.inbox import channel_send
from scripts.inbox.store import InboxError

KEPT = "connector-channels"
TTL = 7 * 24 * 3600
Row = dict[str, Any]


def _send(name: str, key: str, channel: str, row: Row, message: str = "") -> None:
    text, severity = row["text"], row["severity"]
    delivery = hashlib.sha256(f"{key}\0{channel}\0{row['generation']}\0{severity}\0{text}".encode()).hexdigest()
    notice = channel_send.Notice(message or text, severity=severity, channel=channel, delivery=delivery)
    try:
        reached = channel_send.publish(notice, f"connector-{name}")
    except InboxError as exc:
        raise ConnectorError(str(exc)) from exc
    if fault := reached.fault(channel):
        raise ConnectorError(fault)


def _said(blocks: Sequence[tuple[Block, str]]) -> tuple[dict[str, Row], set[str]]:
    """The text of each channel, and the channels a block with an empty text withdraws."""
    given: dict[str, Row] = {}
    ended: set[str] = set()
    for block, text in blocks:
        if not block.channel:
            continue
        if not text:
            ended.add(block.channel)
            continue
        row = given.setdefault(block.channel, {"text": "", "severity": block.severity})
        row["text"] = f"{row['text']}\n{text}" if row["text"] else text
        if block.severity != "info":
            row["severity"] = block.severity
    return given, ended


def _same(row: Row, other: Row) -> bool:
    return (row["text"], row["severity"]) == (other["text"], other["severity"])


def _generation(events: dict[str, Row], event: str, row: Row, last: int) -> int:
    """The one of the same text in force, so that it is sent once; a new one when the event had another text before."""
    own = events.get(event)
    if own:
        return own["generation"] if _same(own, row) else last + 1
    return next((held["generation"] for held in events.values() if _same(held, row)), last + 1)


def _withdraw(name: str, key: str, channel: str, gone: Row | None, standing: dict[str, Row], last: int) -> int:
    message = f"Connector {name} has withdrawn its blocks from channel {channel}."
    if gone and standing:
        if any(_same(gone, row) for row in standing.values()):
            return last
        message = f"Connector {name} has withdrawn this text from channel {channel}:\n{gone['text']}"
    _send(name, key, channel, {"text": "", "severity": "info", "generation": last + 1}, message)
    return last + 1


def reconcile(name: str, home: str, event: str, blocks: Sequence[tuple[Block, str]]) -> None:
    given, ended = _said(blocks)
    key = hashlib.sha256(f"{home}\0{name}".encode()).hexdigest()
    if not given and not state_file.read(KEPT, key, TTL):
        return

    def publish(kept: dict[str, Any]) -> None:
        channels = cast(dict[str, Row], kept.setdefault("channels", {}))
        for channel in dict.fromkeys([*channels, *given]):
            entry = channels.get(channel, {})
            generation = int(entry.get("generation", 0))
            events = cast(dict[str, Row], entry.get("events", {START: entry} if entry.get("text") else {}))
            standing = {} if channel in ended else {other: row for other, row in events.items() if other != event}
            if row := given.get(channel):
                row["generation"] = _generation(events, event, row, generation)
                _send(name, key, channel, row)
                generation = max(generation, row["generation"])
                standing = {other: row if _same(held, row) else held for other, held in standing.items()}
                standing[event] = row
            elif len(standing) < len(events):
                generation = _withdraw(name, key, channel, events.get(event), standing, generation)
            else:
                continue
            channels[channel] = {"generation": generation, "events": standing}

    state_file.update(KEPT, key, TTL, publish)
