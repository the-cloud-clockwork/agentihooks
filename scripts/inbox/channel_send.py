"""Send one text to the inbox of every live session on this host that listens to a channel."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from hooks.context.broadcast import MASTERS_CHANNEL_PREFIX, get_active_sessions
from hooks.context.conditions import INBOX_SEND
from hooks.filters import check as filters
from scripts.inbox import cli, outbox
from scripts.inbox.store import InboxError, InboxStore, new_item_id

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
    failed: tuple[str, ...] = ()
    reason: str = ""

    def fault(self, channel: str) -> str:
        """Why the message did not reach everyone who listens, "" when it did."""
        if self.failed:
            return f"Failed for {_count(self.failed)}: {', '.join(self.failed)} ({self.reason})"
        if self.sent or self.queued:
            return ""
        return f"no live session on this host{f' listening to {channel}' if channel else ''}, so nothing was sent"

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


def receivers(channel: str, skipped: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The addresses that listen and those whose record names no channels. A session reads its mail under its name,
    and under its id only when it has none; a sub agent and a worker run are shown no inbox."""
    listening: dict[str, None] = {}
    unknown: dict[str, None] = {}
    for session, row in get_active_sessions(cleanup=True).items():
        address = row.get("name") or session
        if row.get("sub_agent") or row.get("worker_run") or skipped in (address, session):
            continue
        if channel and "channels" not in row:
            unknown[address] = None
        elif listens(row.get("channels", []), channel):
            listening[address] = None
    return tuple(listening), tuple(unknown)


def screened(text: str) -> str:
    try:
        return filters.screen(INBOX_SEND, text)
    except ValueError as exc:
        raise InboxError(str(exc)) from exc


def body(notice: Notice) -> str:
    text = notice.text.strip()
    if not text:
        raise InboxError("a message needs text")
    if notice.severity != "info":
        text = f"[{notice.severity.upper()}] {text}"
    if notice.ttl_seconds:
        end = datetime.now(timezone.utc) + timedelta(seconds=notice.ttl_seconds)
        text = f"{text}\nValid until {end:%Y-%m-%d %H:%M} UTC."
    return text


def send(notice: Notice, by: str, store: InboxStore | None, *, to_sender: bool = False) -> Reached:
    """A notice with a delivery id writes each item at most once, however often it is sent."""
    if notice.channel.startswith(MASTERS_CHANNEL_PREFIX):
        slug = notice.channel.removeprefix(MASTERS_CHANNEL_PREFIX)
        raise ValueError(
            f"{notice.channel} is a masters channel: master seats post with "
            f"agentihooks swarm {slug} masters-channel say"
        )
    text = body(notice)
    addresses, unknown = receivers(notice.channel, "" if to_sender else by)
    delivery = notice.delivery or new_item_id()
    sent: list[str] = []
    queued: list[str] = []
    for place, address in enumerate(addresses):
        item = outbox.stable_id(delivery, address)
        try:
            found = outbox.post(store, outbox.Post(by, address, text, fyi=True, item=item))
        except InboxError as exc:
            return Reached(tuple(sent), tuple(queued), unknown, addresses[place:], str(exc))
        (queued if found is None else sent).append(address)
    return Reached(tuple(sent), tuple(queued), unknown)


def publish(notice: Notice, by: str) -> Reached:
    """Send what a person or an agent typed."""
    return send(replace(notice, text=screened(notice.text)), by, cli.connected("send"))


def say(notice: Notice) -> str:
    """Send as the calling session, print whom it reached, and return what went wrong, "" for nothing."""
    try:
        reached = publish(notice, sender())
    except InboxError as exc:
        return str(exc)
    print("\n".join(reached.lines()))
    return reached.fault(notice.channel)
