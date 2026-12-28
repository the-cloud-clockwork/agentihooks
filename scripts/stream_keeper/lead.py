"""Gets a stream without a leader to lead again by taking the waiting copies out of its group, one at a time.

A waiting copy can never lead again: its raft snapshot asks for records no server holds. A copy that does not wait
still holds its records and wins the vote once a waiting copy made room for an empty one, which votes for it. When
every copy waits, all are taken out and the servers make the stream anew, empty: its records then come only from the
secured copies. So nothing here runs before every copy is secured.

The servers make a copy that was taken out anew on another server and refuse to take it out when they have none, as
three servers that hold a copy each do. A stream set to one copy is not refused: the waiting copies go, the stream
leads, and set back to its own count the servers make the missing copies anew on the servers they were taken from.
"""

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from nats.aio.client import Client
from nats.errors import TimeoutError as Unheard

from scripts.stream_keeper import watch
from scripts.stream_keeper.mend import Refused, ask

LED_S, AGAIN_S, TRIES = 30.0, 0.5, 60
NO_PLACE, ONE_S, SHOWN_S = 10075, 2.0, 10.0
Told = Callable[[str, Mapping[str, Any]], None]


@dataclass(frozen=True)
class Led:
    """How a stream came to lead again: the leader, the copies taken out in order, and whether the leader kept the
    records it held, which is false for a stream the servers made anew."""

    leader: str
    taken_out: tuple[str, ...]
    kept: bool


def order(stream: watch.Stream) -> tuple[tuple[str, ...], bool]:
    """The copies to take out, in order, and whether a copy with records is left that can lead."""
    waiting = tuple(sorted(one.server for one in stream.copies if one.waiting))
    stands = [one for one in stream.copies if not one.waiting and one.last > 0]
    return (waiting, True) if stands else (stream.holders, False)


async def seen(monitors: Mapping[str, str], name: str) -> watch.Stream | None:
    return (await asyncio.to_thread(watch.read, monitors)).streams.get(name)


def counted(found: watch.Stream, server: str) -> bool:
    """Whether a copy that stands with records still counts the server in its group. It drops the server some moments
    after the removal; a next removal before that lets the servers give the next copy's place to this server, the
    standing copy then never drops it and can never lead."""
    stand = [one for one in found.copies if one.server != server and not one.waiting and one.last > 0]
    return any(server in one.peers for one in stand)


async def gone(monitors: Mapping[str, str], name: str, server: str, before: watch.Copy | None) -> watch.Stream | None:
    """Wait until the server's copy left the group or the stream leads: its copy is gone from its page, or it is a new
    copy that no longer waits, and no copy that stands with records counts the server any more. A server whose page
    does not answer has not said that its copy is gone."""
    stop, found = time.monotonic() + LED_S, None
    while time.monotonic() < stop:
        view = await asyncio.to_thread(watch.read, monitors)
        found = view.streams.get(name)
        now = next((one for one in found.copies if one.server == server), None) if found else None
        left = now is None and server not in view.silent
        anew = now is not None and before is not None and now != before and not now.waiting
        if found is not None and (found.leader or ((left or anew) and not counted(found, server))):
            return found
        await asyncio.sleep(AGAIN_S)
    return found


async def removed(client: Client, name: str, server: str) -> None:
    answer = await ask(client, f"STREAM.PEER.REMOVE.{name}", {"peer": server})
    if answer.get("success") is not True:
        raise Refused(f"{server} was not taken out of {name}: {answer}")


async def one_copy(client: Client, monitors: Mapping[str, str], stream: watch.Stream) -> None:
    """Set the stream to one copy, so that the servers let every other copy go with no server to make it anew on. A
    stream without a leader gives no answer to it: only silence passes, and the pages say when it holds. Pages that
    do not say so in time decide nothing, the answer to the next removal does."""
    try:
        await ask(client, f"STREAM.UPDATE.{stream.name}", {**stream.settings, "num_replicas": 1}, ONE_S)
    except Refused as refusal:
        if not isinstance(refusal.__cause__, Unheard):
            raise
    stop = time.monotonic() + SHOWN_S
    while time.monotonic() < stop:
        found = await seen(monitors, stream.name)
        if found is not None and found.wanted == 1:
            return
        await asyncio.sleep(AGAIN_S)


async def taken(client: Client, monitors: Mapping[str, str], stream: watch.Stream, server: str, tell: Told) -> bool:
    """Take the server's copy out of the group; whether the stream was set to one copy for it, which servers ask for
    that refuse the removal for want of another server to make the copy on, as three that hold a copy each do."""
    try:
        await removed(client, stream.name, server)
        return False
    except Refused as refusal:
        if refusal.code != NO_PLACE or not stream.settings:
            raise
    tell("lowered", {"copies": 1, "of": stream.wanted})
    await one_copy(client, monitors, stream)
    await removed(client, stream.name, server)
    return True


async def raised(client: Client, stream: watch.Stream, lowered: bool, tell: Told) -> None:
    if not lowered:
        return
    answer = await ask(client, f"STREAM.UPDATE.{stream.name}", dict(stream.settings))
    config: Mapping[str, Any] = answer.get("config") or {}
    holds = config.get("num_replicas")
    if holds != stream.wanted:
        raise Refused(f"{stream.name} holds {holds} of its {stream.wanted} copies after it was set back to them")
    tell("raised", {"copies": stream.wanted})


async def lead(
    client: Client, monitors: Mapping[str, str], stream: watch.Stream, tell: Told = lambda step, said: None
) -> Led:
    """Take the waiting copies out until the stream leads; every waiting copy goes, the stream led or not. A stream
    that had to be set to one copy for it is set back to its own once it leads, and `tell` hears both."""
    out, kept = order(stream)
    taken_out, found = list[str](), await seen(monitors, stream.name) or stream
    if found.leader:
        return Led(found.leader, (), True)
    lowered = False
    for server in out:
        before = next((one for one in found.copies if one.server == server), None)
        lowered = await taken(client, monitors, stream, server, tell) or lowered
        taken_out.append(server)
        found = await gone(monitors, stream.name, server, before) or found
    try:
        leader = await led(monitors, stream.name)
    except Refused as error:
        raise Refused(f"{error}; taken out were {taken_out}") from error
    await raised(client, stream, lowered, tell)
    return Led(leader, tuple(taken_out), kept and leader not in taken_out)


async def led(monitors: Mapping[str, str], name: str, within_s: float = LED_S) -> str:
    """The server that leads the stream; a refusal when none does in time."""
    stop = time.monotonic() + within_s
    while time.monotonic() < stop:
        found = await seen(monitors, name)
        if found is not None and found.leader:
            return found.leader
        await asyncio.sleep(AGAIN_S)
    raise Refused(f"{name} has no leader {within_s:.0f} s after its waiting copies were taken out")


async def hand(client: Client, monitors: Mapping[str, str], name: str, server: str) -> bool:
    """Give the lead to the server when it holds a current copy and another leads; whether it leads at the end."""
    for _ in range(TRIES):
        found = await seen(monitors, name)
        if found is None or not found.leader or server not in found.holders or server in found.late:
            return False
        if found.leader == server:
            return True
        await ask(client, f"STREAM.LEADER.STEPDOWN.{name}", {"placement": {"preferred": server}})
        await asyncio.sleep(AGAIN_S)
    return False
