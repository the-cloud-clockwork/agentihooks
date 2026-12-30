"""Send one account update to NATS and wait until every server confirmed it.

Every server answers an account update for itself, and one that did not get it goes on with the account it had. So the
servers are asked who they are first, and the update is sent again until each of them has confirmed.
"""

import asyncio
import json
import time
from collections.abc import Callable
from importlib import import_module
from typing import Any

from scripts.events import nkey
from scripts.hive import auth, nats_layout

PING = "$SYS.REQ.SERVER.PING"
CLAIMS_UPDATE = "$SYS.REQ.CLAIMS.UPDATE"
CLAIMS_LOOKUP = "$SYS.REQ.ACCOUNT.{}.CLAIMS.LOOKUP"
ROUND_S = 1.0

Answer = dict[str, Any]


class Servers:
    """The servers one ping found: the names of those that answered and of those the JetStream leader lists, and how many
    any of them counts, a server that is down included for as long as it is counted."""

    def __init__(self) -> None:
        self.answered: set[str] = set()
        self.listed: set[str] = set()
        self.count = 1

    def hear(self, answer: Answer) -> bool:
        """Take one answer in; True once as many servers answered as any of them counts."""
        stats = _part(answer, "statsz")
        meta = _part(_part(stats, "jetstream"), "meta")
        replicas: list[Answer] = meta.get("replicas") or []
        active: int = stats.get("active_servers") or 0
        size: int = meta.get("cluster_size") or 0
        self.answered.add(_name(answer))
        self.listed.update(replica["name"] for replica in replicas)
        self.count = max(self.count, active, size)
        return len(self.answered) >= self.count

    def missing(self, confirmed: set[str]) -> list[str]:
        """The servers that have not confirmed: by name, and the ones nobody named by their number."""
        known = self.answered | self.listed
        unnamed = self.count - len(known | confirmed)
        return [*sorted(known - confirmed), *([f"{unnamed} without a name"] if unnamed > 0 else [])]


def _part(answer: Answer, name: str) -> Answer:
    found: Answer | None = answer.get(name)
    return found or {}


def _name(answer: Answer) -> str:
    return answer["server"]["name"]


async def ask(
    client: Any,
    subject: str,
    payload: bytes,
    done: Callable[[Any], bool],
    until: float,
    read: Callable[[bytes], Any] = json.loads,
) -> None:
    """Hand every answer to one request to done, until it says that all are in or the time is over."""
    from nats.errors import TimeoutError as NoMore

    inbox = client.new_inbox()
    answers = await client.subscribe(inbox)
    try:
        await client.publish(subject, payload, reply=inbox)
        while (left := until - time.monotonic()) > 0:
            try:
                message = await answers.next_msg(timeout=left)
            except NoMore:
                return
            if message.data and done(read(message.data)):
                return
    finally:
        await answers.unsubscribe()


def _crossings(nats: Answer) -> set[tuple[str, str]]:
    """What an account offers other accounts and takes from them, as pairs of a direction and the subject's name here."""
    found = set[tuple[str, str]]()
    for field in ("exports", "imports"):
        listed: list[dict[str, str]] = nats.get(field) or []
        found.update((field, one.get("local_subject") or one["subject"]) for one in listed)
    return found


async def _keeps_all(client: Any, jwt: str) -> None:
    """Refuse an update that lacks a subject the account shares with another one on any server now. One that cannot be
    read is left to the servers, which refuse it."""
    try:
        wanted = nkey.claims(jwt)
    except nkey.NkeyError:
        return
    servers, held = Servers(), list[Answer]()
    await ask(client, PING, b"", servers.hear, time.monotonic() + ROUND_S)

    def hold(claims: Answer) -> bool:
        held.append(claims["nats"])
        return len(held) >= servers.count

    lookup = CLAIMS_LOOKUP.format(wanted["sub"])
    await ask(client, lookup, b"", hold, time.monotonic() + ROUND_S, lambda data: nkey.claims(data.decode()))
    kept = _crossings(wanted["nats"])
    lost = {
        (field, subject)
        for claims in held
        for field, subject in _crossings(claims)
        if not any(field == other and nats_layout.covers(wide, subject) for other, wide in kept)
    }
    if lost:
        named = ", ".join(f"{subject} in {field}" for field, subject in sorted(lost))
        raise auth.HiveError(
            f"refusing to push an update of the NATS account {wanted['name']} that would take away {named}; "
            "the hub signer record or the users file it was signed from lists fewer accounts"
        )


async def _confirmed_by_all(client: Any, jwt: str, timeout_s: float) -> list[str]:
    until = time.monotonic() + timeout_s
    confirmed: set[str] = set()
    while True:
        servers = Servers()
        await ask(client, PING, b"", servers.hear, min(time.monotonic() + ROUND_S, until))

        def confirm(answer: Answer, servers: Servers = servers) -> bool:
            if "error" in answer:
                raise auth.HiveError(f"NATS refused the account update ({answer['error'].get('description')})")
            confirmed.add(_name(answer))
            return not servers.missing(confirmed)

        await ask(client, CLAIMS_UPDATE, jwt.encode(), confirm, min(time.monotonic() + ROUND_S, until))
        missing = servers.missing(confirmed)
        if servers.answered and not missing:
            return sorted(confirmed)
        if time.monotonic() >= until:
            raise auth.HiveError(
                f"the account update is not confirmed by every NATS server within {timeout_s:g} s; "
                f"missing: {', '.join(missing) if servers.answered else 'all, no server said who it is'}"
            )


async def connect(url: str, credentials: str, timeout_s: float) -> Any:
    """A client that never comes back by itself once its connection ends."""
    library: Any = import_module("nats")
    bus: Any = import_module("scripts.events.nats")
    options: dict[str, Any] = {"name": bus.connection_name(), **bus.auth_options(credentials)}
    async with asyncio.timeout(timeout_s):
        return await library.connect(url, allow_reconnect=False, connect_timeout=timeout_s, **options)


async def send(url: str, credentials: str, jwt: str, timeout_s: float) -> list[str]:
    """Send one account update over the system account and return the servers' names once every one confirmed it."""
    client = await connect(url, credentials, timeout_s)
    try:
        await _keeps_all(client, jwt)
        return await _confirmed_by_all(client, jwt, timeout_s)
    finally:
        await client.close()
