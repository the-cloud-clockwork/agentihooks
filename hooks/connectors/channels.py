from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any, cast

from hooks import state_file
from hooks.connectors.contract import Block, ConnectorError
from scripts.inbox import channel_send
from scripts.inbox.store import InboxError

KEPT = "connector-channels"
TTL = 7 * 24 * 3600


def reconcile(name: str, home: str, blocks: Sequence[tuple[Block, str]]) -> None:
    grouped: dict[str, list[str]] = {}
    severities: dict[str, str] = {}
    for block, text in blocks:
        if block.channel and text:
            grouped.setdefault(block.channel, []).append(text)
            if block.severity != "info" or block.channel not in severities:
                severities[block.channel] = block.severity
    key = hashlib.sha256(f"{home}\0{name}".encode()).hexdigest()
    if not grouped and not state_file.read(KEPT, key, TTL):
        return

    def publish(kept: dict[str, Any]) -> None:
        previous = cast(dict[str, dict[str, Any]], kept.setdefault("channels", {}))
        for channel in dict.fromkeys([*previous, *grouped]):
            text = "\n".join(grouped.get(channel, []))
            severity = severities.get(channel, "info")
            old = previous.get(channel, {})
            if not text and not old.get("text"):
                continue
            changed = (text, severity) != (old.get("text"), old.get("severity"))
            generation = int(old.get("generation", 0)) + int(changed)
            delivery = hashlib.sha256(f"{key}\0{channel}\0{generation}\0{severity}\0{text}".encode()).hexdigest()
            message = text or f"Connector {name} has withdrawn its blocks from channel {channel}."
            notice = channel_send.Notice(message, severity=severity, channel=channel, delivery=delivery)
            try:
                reached = channel_send.publish(notice, f"connector-{name}")
            except InboxError as exc:
                raise ConnectorError(str(exc)) from exc
            if fault := reached.fault(channel):
                raise ConnectorError(fault)
            previous[channel] = {"text": text, "severity": severity, "generation": generation}

    state_file.update(KEPT, key, TTL, publish)
