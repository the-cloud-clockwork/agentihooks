"""Gets a stream without a leader to lead again by taking the waiting copies out of its group, one at a time.

A waiting copy can never lead again: its raft snapshot asks for records no server holds. A copy that does not wait
still holds its records and wins the vote once a waiting copy made room for an empty one, which votes for it. When
every copy waits, all are taken out and the servers make the stream anew, empty: its records then come only from the
secured copies. So nothing here runs before every copy is secured.
"""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass

from nats.aio.client import Client

from scripts.stream_keeper import watch
from scripts.stream_keeper.mend import Refused, ask

LED_S, AGAIN_S, TRIES = 30.0, 0.5, 60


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


async def gone(monitors: Mapping[str, str], name: str, server: str, before: watch.Copy | None) -> watch.Stream | None:
    """Wait until the server's copy left the group or the stream leads: its copy is gone from its page, or it is a new
    copy that no longer waits. A server whose page does not answer has not said that its copy is gone."""
    stop, found = time.monotonic() + LED_S, None
    while time.monotonic() < stop:
        view = await asyncio.to_thread(watch.read, monitors)
        found = view.streams.get(name)
        now = next((one for one in found.copies if one.server == server), None) if found else None
        left = now is None and server not in view.silent
        anew = now is not None and before is not None and now != before and not now.waiting
        if found is not None and (found.leader or left or anew):
            return found
        await asyncio.sleep(AGAIN_S)
    return found


async def lead(client: Client, monitors: Mapping[str, str], stream: watch.Stream) -> Led:
    """Take the waiting copies out until the stream leads; every waiting copy goes, the stream led or not."""
    out, kept = order(stream)
    taken, found = list[str](), await seen(monitors, stream.name) or stream
    if found.leader:
        return Led(found.leader, (), True)
    for server in out:
        before = next((one for one in found.copies if one.server == server), None)
        answer = await ask(client, f"STREAM.PEER.REMOVE.{stream.name}", {"peer": server})
        if answer.get("success") is not True:
            raise Refused(f"{server} was not taken out of {stream.name}: {answer}")
        taken.append(server)
        found = await gone(monitors, stream.name, server, before) or found
    try:
        leader = await led(monitors, stream.name)
    except Refused as error:
        raise Refused(f"{error}; taken out were {taken}") from error
    return Led(leader, tuple(taken), kept and leader not in taken)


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
