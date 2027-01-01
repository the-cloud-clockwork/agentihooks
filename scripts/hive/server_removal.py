"""Take one stopped NATS server out of the group of servers that must agree, once and for good.

A server whose pod is gone still counts there, so the others wait for a vote that never comes. The server that is asked
removes any member, a running one too, so everything that makes a removal safe is read here first, and one answer that
does not come is a refusal. docs/reference/swarm-bus-scope.md has the way back.
"""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any

import yaml

from scripts.events import nkey
from scripts.hive import account_push, auth, nats_grant, nats_trust

STATUS = "$SYS.REQ.SERVER.PING.JSZ"
RAFT = "$SYS.REQ.SERVER.PING.RAFTZ"
CONNECTIONS = "$SYS.REQ.SERVER.PING.CONNZ"
REMOVE = "$JS.API.SERVER.REMOVE"
READER = "server-removal"
READS = ("STREAM.NAMES", "STREAM.INFO.*", "CONSUMER.NAMES.*", "CONSUMER.INFO.*.*")
LEFT = 3
CONNECT_S = 10.0
FIRST_S = 10.0
HELD_S = 1.0
ANSWER_S = 0.5
AGAIN_S = 0.02
GONE_S = 10.0
STARTS_S = 300
AT_ONCE = 64
PAGE = 1024
MANY = 100_000
NOT_FOUND = 404
UNNAMED = "Server name unknown at this time (peerID: {})"
DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

Answer = dict[str, Any]


@dataclass(frozen=True)
class Backup:
    """A backup by the service user or the connection name it reads with, and when it starts."""

    name: str
    schedule: str


@dataclass(frozen=True)
class Asked:
    name: str
    kept: tuple[str, ...]
    backups: tuple[Backup, ...]


@dataclass
class Reading:
    """What the servers said in one go."""

    answered: set[str] = field(default_factory=set[str])
    status: dict[str, Answer] = field(default_factory=dict[str, Answer])
    connections: dict[str, Answer] = field(default_factory=dict[str, Answer])
    behind: set[str] = field(default_factory=set[str])
    unheld: list[str] = field(default_factory=list[str])
    missing: list[str] = field(default_factory=list[str])


def _part(held: Answer, name: str) -> Answer:
    found: Answer | None = held.get(name)
    return found or {}


def _items(held: Answer, name: str) -> list[Answer]:
    found: list[Answer] | None = held.get(name)
    return found or []


def member_id(name: str) -> str:
    """The id a server has in the group. Another server that restarts without it knows it by nothing else."""
    return "".join(DIGITS[byte % len(DIGITS)] for byte in hashlib.sha256(name.encode()).digest()[:8])


def kept(name: str, values: Path | str, released: Path | str) -> tuple[str, ...]:
    """The servers the values file runs, named like the one to remove."""
    text = Path(values).read_text()
    if text != Path(released).read_text():
        raise auth.HiveError(f"{values} and {released} differ, so a change of the servers is not released yet")
    group, _, number = name.rpartition("-")
    if not group or not number.isdigit():
        raise auth.HiveError(f"{name} is no server's name; it ends in its number")
    try:
        held: Answer = yaml.safe_load(text)
        count = int(held["config"]["cluster"]["replicas"])
        start = int(_part(held["statefulSet"]["merge"]["spec"], "ordinals").get("start", 0))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise auth.HiveError(f"{values} does not say which servers run ({type(error).__name__})") from None
    return tuple(f"{group}-{each}" for each in range(start, start + count))


def starting(backup: Backup, now: float) -> bool:
    """Whether a backup starts within a minute or started so lately that it may not have signed in yet."""
    croniter: Any = import_module("croniter").croniter
    if len(backup.schedule.split()) != 5 or not croniter.is_valid(backup.schedule):
        raise auth.HiveError(f"the schedule of the backup {backup.name} is not one of five fields: {backup.schedule}")
    ahead = datetime.fromtimestamp(now + 60, UTC)
    last: datetime = croniter(backup.schedule, ahead).get_prev(datetime)
    return now - last.timestamp() < STARTS_S


def _copies(reading: Reading) -> Iterator[tuple[str, str, Answer]]:
    """Every stream and consumer each server holds: the server, what it is and its group."""
    for server, status in reading.status.items():
        for account in _items(status, "account_details"):
            for stream in _items(account, "stream_detail"):
                yield server, f"the stream {stream['name']}", _part(stream, "cluster")
                for consumer in _items(stream, "consumer_detail"):
                    what = f"the consumer {consumer['name']} of {stream['name']}"
                    yield server, what, _part(consumer, "cluster")


def _raft_groups(told: dict[str, Answer]) -> Iterator[tuple[str, str, Answer]]:
    """Each server, a group it votes in and how far it is there."""
    for server, accounts in told.items():
        for account in accounts:
            for name in _part(accounts, account):
                yield server, name, accounts[account][name]


def _level(member: Answer) -> bool:
    return bool(member.get("current")) and not (member.get("offline") or member.get("pending"))


def _group(reading: Reading) -> tuple[str, Answer]:
    """The leader every server names and its view of the group; an empty name when they do not agree."""
    metas = {name: _part(status, "meta_cluster") for name, status in reading.status.items()}
    named: set[str] = {meta.get("leader") or "" for meta in metas.values()}
    leader = named.pop() if len(named) == 1 else ""
    return (leader, metas[leader]) if leader in metas else ("", {})


def _membership(asked: Asked, reading: Reading) -> Iterator[str]:
    leader, meta = _group(reading)
    if not leader:
        led_by = {_part(status, "meta_cluster").get("leader") for status in reading.status.values()}
        if led_by == {asked.name}:
            yield f"{asked.name} leads the group"
        else:
            yield "the running servers do not name one of them as the group's leader"
        return
    members: dict[str, Answer] = {member["peer"]: member for member in _items(meta, "replicas")}
    number = member_id(asked.name)
    leaving = members.pop(number, None)
    if any(member.get("name") == asked.name for member in members.values()):
        yield f"the group knows {asked.name} by another number than {number}"
    if leaving and leaving.get("name") == UNNAMED.format(number):
        yield f"the group knows {asked.name} by its number {number} alone: {leader} restarted since that server ran"
    elif leaving and leaving.get("name") != asked.name:
        yield f"the group gives the number {number} to {leaving.get('name')}, not to {asked.name}"
    if leaving is None:
        yield f"{asked.name} is no member of the group"
    elif not leaving.get("offline") or leaving.get("current"):
        yield f"the group does not show {asked.name} as stopped"
    left = {member_id(leader), *members}
    if left != {member_id(each) for each in asked.kept} or meta.get("cluster_size") != len(left) + 1:
        yield f"the group would not be {', '.join(asked.kept)} afterwards"
    for peer, member in members.items():
        if not _level(member):
            yield f"{member.get('name') or peer} is not current in the group"


def _held(asked: Asked, reading: Reading) -> Iterator[str]:
    """What names the leaving server, and each copy that is not level."""
    leaving = {asked.name, member_id(asked.name)}
    holders: dict[str, set[str]] = {}
    led: dict[str, Answer] = {}
    for server, what, group in _copies(reading):
        holders.setdefault(what, set()).add(server)
        members = [*_items(group, "replicas"), *_items(_part(group, "desired"), "replicas")]
        named: set[str | None] = {member.get(key) for member in members for key in ("name", "peer")}
        if leaving & {group.get("leader"), *named}:
            yield f"{what} names {asked.name}"
        if group.get("leader") == server:
            led[what] = group
    for what, servers in holders.items():
        group = led.get(what)
        if group is None:
            yield f"{what} has no leader"
            continue
        copies = _items(group, "replicas")
        places: set[str] = {group["leader"], *(copy["name"] for copy in copies)}
        if group.get("desired"):
            yield f"{what} is moving"
        if not all(_level(copy) for copy in copies) or servers != places:
            yield f"{what} has a copy that is not level"


def _backups(asked: Asked, reading: Reading, signer: nats_grant.Signer, now: float) -> Iterator[str]:
    connections = [
        connection for listed in reading.connections.values() for connection in _items(listed, "connections")
    ]
    signed_in = {connection.get(key) for connection in connections for key in ("name", "authorized_user")}
    for backup in asked.backups:
        pod = "@" in backup.name and any(
            re.fullmatch(rf"{re.escape(backup.name)}-[0-9]+-[a-z0-9]+", connection.get("name") or "")
            for connection in connections
        )
        if pod or signed_in & {backup.name, nats_trust.service_user(signer.account, backup.name).public}:
            yield f"the backup {backup.name} runs"
        elif starting(backup, now):
            yield f"the backup {backup.name} starts about now"


def refusals(asked: Asked, reading: Reading, signer: nats_grant.Signer, now: float) -> list[str]:
    """Everything that speaks against the removal; none means that it is safe."""
    found = list(reading.missing)
    if asked.name in asked.kept:
        found.append(f"{asked.name} is one of the servers the values file runs")
    if len(asked.kept) < LEFT:
        found.append(f"{len(asked.kept)} servers would be left, fewer than {LEFT}")
    if not asked.backups:
        found.append("no backup is named, so none can be ruled out")
    if asked.name in reading.answered:
        found.append(f"{asked.name} answers")
    found += [f"{other} runs and is not in the values file" for other in _others(asked, reading)]
    if not reading.missing:
        found += _membership(asked, reading)
    found += dict.fromkeys(_held(asked, reading))
    found += [f"{group} is not applied as far as it is agreed" for group in sorted(reading.behind)]
    found += reading.unheld
    return [*found, *_backups(asked, reading, signer, now)]


def _others(asked: Asked, reading: Reading) -> list[str]:
    return sorted(reading.answered - {asked.name, *asked.kept})


def shown(asked: Asked, reading: Reading) -> str:
    """The group in lines, as its leader sees it."""
    leader, meta = _group(reading)
    if not leader:
        return "the group: none of the servers that stay is named as its leader by all of them"
    lines = [f"the group of {meta.get('cluster_size')}, {meta.get('quorum_needed')} must agree:", f"  {leader}: leads"]
    for member in _items(meta, "replicas"):
        name = asked.name if member["peer"] == member_id(asked.name) else member.get("name")
        state = "stopped" if member.get("offline") else "current" if _level(member) else "behind"
        lines.append(f"  {name}: {state}, last heard {member.get('active', 0) / 1e9:.1f} s ago")
    return "\n".join(lines)


@dataclass
class Reader:
    """The system login, which asks the servers and removes one, and a login that reads the names of what is stored."""

    system: Any
    names: Any
    signer: nats_grant.Signer
    asked: Asked

    async def _all(self, reading: Reading, what: str, subject: str, until: float, **options: Any) -> dict[str, Answer]:
        """One answer of every server that stays; the ones that gave none are missing."""
        found: dict[str, Answer] = {}

        def hear(answer: Answer) -> bool:
            name: str = answer["server"]["name"]
            reading.answered.add(name)
            data: Answer | None = answer.get("data")
            if data is not None and not answer.get("error"):
                found[name] = data
            return found.keys() >= {*self.asked.kept}

        await account_push.ask(self.system, subject, json.dumps(options).encode(), hear, until)
        lacking = [name for name in self.asked.kept if name not in found]
        reading.missing += [f"{name} does not answer about its {what}" for name in lacking]
        return {name: data for name, data in found.items() if name in self.asked.kept}

    async def _pinged(self, reading: Reading) -> None:
        def hear(answer: Answer) -> bool:
            reading.answered.add(answer["server"]["name"])
            return False

        await account_push.ask(self.system, account_push.PING, b"", hear, time.monotonic() + ANSWER_S)

    async def _applied(self, reading: Reading, until: float) -> None:
        """Each group on each server has to be seen once with everything agreed also applied."""
        level: set[str] = set()
        while True:
            seen: set[str] = set()
            for account in ("", self.signer.account.public):
                told = await self._all(reading, "agreement", RAFT, until, account=account)
                for server, name, group in _raft_groups(told):
                    seen.add(f"{name} on {server}")
                    if group["applied"] == group["committed"] and not group.get("catching_up"):
                        level.add(f"{name} on {server}")
            reading.behind = seen - level
            if reading.missing or not reading.behind or time.monotonic() + AGAIN_S >= until:
                return
            await asyncio.sleep(AGAIN_S)

    async def _api(self, call: str, until: float, **body: Any) -> Answer:
        left = max(until - time.monotonic(), 0.001)
        message = await self.names.request(f"$JS.API.{call}", json.dumps(body).encode(), timeout=left)
        return json.loads(message.data)

    async def _listed(self, call: str, kind: str, until: float) -> list[str]:
        """The names the group has given out, whether or not a server that runs holds them."""
        found: list[str] = []
        while True:
            answer = await self._api(call, until, offset=len(found))
            error = _part(answer, "error")
            if error.get("code") == NOT_FOUND:
                return found
            if error:
                raise auth.HiveError(f"{call} is refused: {error.get('description')}")
            listed: list[str] | None = answer.get(kind)
            page = listed or []
            found += page
            if not page or len(found) >= answer.get("total", 0):
                return found

    async def _given(self, until: float) -> dict[str, str]:
        """Every stream and consumer the group has given out, with the request that asks for it alone."""
        streams = await self._listed("STREAM.NAMES", "streams", until)
        given = {f"the stream {name}": f"STREAM.INFO.{name}" for name in streams}
        gate = asyncio.Semaphore(AT_ONCE)

        async def consumers(stream: str) -> None:
            async with gate:
                for name in await self._listed(f"CONSUMER.NAMES.{stream}", "consumers", until):
                    given[f"the consumer {name} of {stream}"] = f"CONSUMER.INFO.{stream}.{name}"

        await asyncio.gather(*(consumers(stream) for stream in streams))
        return given

    async def _unheld(self, what: str, call: str, until: float) -> str:
        """Why something no running server holds speaks against the removal; nothing if it ended meanwhile."""
        with suppress(Exception):
            if _part(await self._api(call, until), "error").get("code") == NOT_FOUND:
                return ""
        return f"no running server holds {what}"

    async def read(self, within_s: float) -> Reading:
        until, reading, given = time.monotonic() + within_s, Reading(), dict[str, str]()

        async def stored() -> None:
            """The names first: what no server holds then has ended since, or stands on no running server."""
            try:
                given.update(await self._given(until))
            except Exception as error:
                reading.missing.append(f"the names of the streams and consumers cannot be read ({_why(error)})")
            wanted = {"accounts": True, "streams": True, "consumer": True, "limit": PAGE}
            reading.status = await self._all(reading, "streams", STATUS, until, **wanted)

        async def connections() -> None:
            told = await self._all(reading, "connections", CONNECTIONS, until, auth=True, limit=MANY)
            reading.connections = told

        await asyncio.gather(stored(), connections(), self._pinged(reading), self._applied(reading, until))
        reading.missing = list(dict.fromkeys(reading.missing))
        held = {what for _, what, _ in _copies(reading)}
        asks = [self._unheld(what, call, until) for what, call in given.items() if what not in held]
        reading.unheld = [why for why in await asyncio.gather(*asks) if why]
        return reading

    async def remove(self) -> None:
        """Ask once. The answer comes when the group has agreed; without one nothing is sent again."""
        body = json.dumps({"peer": self.asked.name, "peer_id": member_id(self.asked.name)}).encode()
        try:
            answer: Answer = json.loads((await self.system.request(REMOVE, body, timeout=GONE_S)).data)
        except Exception as error:
            raise auth.HiveError(f"the removal was sent once and has no answer ({_why(error)})") from None
        if not answer.get("success"):
            raise auth.HiveError(f"the group refused the removal ({_part(answer, 'error').get('description')})")


def _why(error: Exception) -> str:
    return str(error) or type(error).__name__


def _names_login(signer: nats_grant.Signer) -> str:
    """A login of the swarm account that may only list names and read what a stream or a consumer is."""
    permissions = {"publish": [f"$JS.API.{read}" for read in READS], "subscribe": ["_INBOX.>"]}
    return nats_trust.service_creds(signer.account, {"user": READER, "permissions": permissions})


async def _removed(reader: Reader) -> str:
    """Read everything again, remove the server while that reading is fresh, and show the group afterwards."""
    asked, began = reader.asked, time.monotonic()
    reading = await reader.read(HELD_S)
    found = refusals(asked, reading, reader.signer, time.time())
    took = time.monotonic() - began
    if took > HELD_S:
        found.append(f"the last reading took {took:.2f} s, more than {HELD_S:g} s")
    if found:
        raise auth.HiveError(_listed(asked, found))
    failed = ""
    try:
        await reader.remove()
    except auth.HiveError as error:
        failed = str(error)
    until = time.monotonic() + GONE_S
    while True:
        after = await reader.read(FIRST_S)
        leader, meta = _group(after)
        gone = bool(leader) and all(one["peer"] != member_id(asked.name) for one in _items(meta, "replicas"))
        if failed or gone or time.monotonic() >= until:
            break
        await asyncio.sleep(AGAIN_S)
    if failed or not gone:
        failed = failed or f"the group still counts {asked.name}"
        raise auth.HiveError(f"{failed}; do not repeat it before the group is read\n{shown(asked, after)}")
    return f"removed {asked.name}\n{shown(asked, after)}"


def _listed(asked: Asked, found: list[str]) -> str:
    return "\n  ".join([f"{asked.name} stays, nothing was changed:", *found])


async def _run(signer: nats_grant.Signer, asked: Asked, confirm: str, say: Callable[[str], None]) -> str:
    opened: list[Any] = []

    async def client(credentials: str) -> Any:
        opened.append(await account_push.connect(signer.url, credentials, CONNECT_S))
        return opened[-1]

    try:
        reader = Reader(await client(signer.system_credentials), await client(_names_login(signer)), signer, asked)
        began = time.monotonic()
        reading = await reader.read(FIRST_S)
        say(f"{shown(asked, reading)}\nread in {time.monotonic() - began:.2f} s")
        if found := refusals(asked, reading, signer, time.time()):
            raise auth.HiveError(_listed(asked, found))
        if not confirm:
            return (
                f"nothing speaks against it: --confirm {asked.name} would remove it and leave {', '.join(asked.kept)}"
            )
        return await _removed(reader)
    finally:
        closing: list[Awaitable[Any]] = [each.close() for each in opened]
        await asyncio.gather(*closing, return_exceptions=True)


def run(signer: nats_grant.Signer, asked: Asked, confirm: str = "", say: Callable[[str], None] = print) -> str:
    """Print the group and what speaks against the removal; remove only when the name is given a second time."""
    if confirm and confirm != asked.name:
        raise auth.HiveError(f"--confirm names {confirm}, not {asked.name}")
    from nats.errors import Error

    try:
        return asyncio.run(_run(signer, asked, confirm, say))
    except (Error, OSError, nkey.NkeyError) as error:
        raise auth.HiveError(f"the NATS servers cannot be asked ({_why(error)})") from None
