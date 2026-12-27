"""Send one text to the inbox of every live session on this host that listens to a channel."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from hooks.context.broadcast import MASTERS_CHANNEL_PREFIX, get_active_sessions
from hooks.context.conditions import INBOX_SEND
from hooks.filters import check as filters
from scripts.inbox import cli, outbox
from scripts.inbox.store import InboxError, new_item_id

SCOPE = "Sessions on other hosts are not reached."


@dataclass(frozen=True)
class Notice:
    text: str
    severity: str = "info"
    ttl_seconds: int = 0
    channel: str = ""
    delivery: str = ""


@dataclass(frozen=True)
class Reached:
    sent: tuple[str, ...]
    queued: tuple[str, ...]
    unknown: tuple[str, ...]

    def lines(self) -> list[str]:
        found = [f"Sent to the inbox of {_count(self.sent)}: {', '.join(self.sent)}"] if self.sent else []
        if self.queued:
            found.append(f"Queued until the store answers for {_count(self.queued)}: {', '.join(self.queued)}")
        if self.unknown:
            found.append(f"Not sent, no channel recorded yet for {_count(self.unknown)}: {', '.join(self.unknown)}")
        return [*found, SCOPE]


def _count(names: tuple[str, ...]) -> str:
    return f"{len(names)} session{'' if len(names) == 1 else 's'}"


def sender() -> str:
    try:
        return cli.identity()
    except InboxError:
        return cli.BROADCAST


def listens(channels: list[str], channel: str) -> bool:
    return not channel or channel in channels or "*" in channels


def receivers(channel: str, me: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The addresses that listen and those whose record names no channels. A session reads its mail under its name,
    and under its id only when it has none; a sub agent reads no inbox."""
    listening: dict[str, None] = {}
    unknown: dict[str, None] = {}
    rows: dict[str, dict[str, Any]] = get_active_sessions(cleanup=True)
    for session, row in rows.items():
        address = row.get("name") or session
        if row.get("sub_agent") or address == me:
            continue
        if channel and "channels" not in row:
            unknown[address] = None
        elif listens(row.get("channels", []), channel):
            listening[address] = None
    return tuple(listening), tuple(unknown)


def body(notice: Notice) -> str:
    try:
        text = filters.screen(INBOX_SEND, notice.text.strip())
    except ValueError as exc:
        raise InboxError(str(exc)) from exc
    if not text:
        raise InboxError("a message needs text")
    if notice.severity != "info":
        text = f"[{notice.severity.upper()}] {text}"
    if notice.ttl_seconds:
        end = datetime.now(timezone.utc) + timedelta(seconds=notice.ttl_seconds)
        text = f"{text}\nValid until {end:%Y-%m-%d %H:%M} UTC."
    return text


def send(notice: Notice, by: str = "") -> Reached:
    """delivery fixes the item ids, so a retry of the same send writes each item at most once."""
    if notice.channel.startswith(MASTERS_CHANNEL_PREFIX):
        slug = notice.channel.removeprefix(MASTERS_CHANNEL_PREFIX)
        raise ValueError(
            f"{notice.channel} is a masters channel: master seats post with "
            f"agentihooks swarm {slug} masters-channel say"
        )
    text = body(notice)
    me = by or sender()
    addresses, unknown = receivers(notice.channel, me)
    if not addresses:
        where = f" listening to {notice.channel}" if notice.channel else ""
        raise InboxError(f"no live session on this host{where}, so nothing was sent")
    store = cli.connected("send")
    delivery = notice.delivery or new_item_id()
    sent: list[str] = []
    queued: list[str] = []
    for address in addresses:
        item = outbox.stable_id(delivery, address)
        found = outbox.post(store, outbox.Post(me, address, text, fyi=True, item=item))
        (queued if found is None else sent).append(address)
    return Reached(tuple(sent), tuple(queued), unknown)
