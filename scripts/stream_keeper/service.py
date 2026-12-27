"""The keeper's loop: sees a stream of the swarm without a leader and brings it back, always by the same steps.

1. A kept stream has had no leader for `leaderless_s` while every server answers and the metadata has a leader.
2. Every copy of it is secured: the stream's folder of each server that holds one is copied into the rescue folder.
3. Each secured copy is read by a lone server; for every subject the record with the highest sequence counts.
4. The waiting copies are taken out of the group, one at a time, until the stream leads.
5. The gate of the swarm is held, so no process works on records that are still being written back.
6. What the leading stream lacks is written back from the copies, then every subject of the copies is read back.
7. Only when nothing is missing the gate is opened again as the copies held it.

A step that fails stops the repair: the copies stay in the rescue folder, the gate stays held, the journal says where
it stopped, and nothing is tried again for that stream until `stopped.json` is removed from its rescue folder.
"""

import asyncio
import json
import shutil
import tarfile
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nats.aio.client import Client
from nats.errors import Error as NatsError

from scripts.scheduler.process_timer import async_wait as scheduled_wait
from scripts.stream_keeper import alone, files, lead, mend, watch

HELD = b"held by the stream keeper"
OPEN = "records"
SETTLE_S = 2.0
MOST_FILL = 200_000
KEPT_RUNS = 2
FILLER = "_keeper_fill"
STOPPED = "stopped.json"


@dataclass(frozen=True)
class Settings:
    """`stores` names for every server the folder that holds its `jetstream`, or the url of the file server beside it,
    which then wants the token of `token_file`; `lead_on` the server that should lead the kept streams, none when
    empty."""

    url: str
    monitors: Mapping[str, str]
    stores: Mapping[str, str]
    streams: tuple[str, ...]
    rescue: Path
    binary: str
    gate_stream: str = "KV_swarm-records"
    gate_subject: str = "$KV.swarm-records._gate"
    leaderless_s: float = 20.0
    tick_s: float = 5.0
    lead_on: str = ""
    token_file: str = ""
    connect: Mapping[str, Any] = field(default_factory=dict[str, Any])

    @classmethod
    def load(cls, path: Path) -> "Settings":
        held: dict[str, Any] = json.loads(path.read_text())
        rest: dict[str, Any] = {key: value for key, value in held.items() if key not in ("rescue", "streams")}
        return cls(rescue=Path(held["rescue"]), streams=tuple(held["streams"]), **rest)


class CannotFinish(Exception):
    """The repair can not end safely: everything is kept as it is."""


@dataclass
class Outcome:
    stream: str
    began: str
    leader: str = ""
    taken_out: tuple[str, ...] = ()
    kept: bool = False
    copies: dict[str, dict[str, int]] = field(default_factory=dict)
    floor: int = 0
    written: int = 0
    raced: int = 0
    filled: int = 0
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


async def to_copy(url: str) -> Client:
    """A connection to the lone server of a secured copy."""
    client = Client()
    await client.connect(url, connect_timeout=5)
    return client


class Keeper:
    def __init__(self, settings: Settings, tell: Callable[[dict[str, Any]], None] = lambda _: None) -> None:
        self.settings, self.tell = settings, tell
        self.since = dict[str, float]()
        self.held_gate: mend.Record | None = None
        settings.rescue.mkdir(parents=True, exist_ok=True)

    def note(self, stream: str, step: str, said: Mapping[str, Any] | None = None) -> None:
        """One line of the journal, also handed to `tell`."""
        line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stream": stream, "step": step, **(said or {})}
        with (self.settings.rescue / "journal.jsonl").open("a") as journal:
            journal.write(json.dumps(line) + "\n")
        self.tell(line)

    def secure(self, stream: watch.Stream, folder: Path) -> dict[str, Path]:
        """Copy the stream's folder of every server that holds a copy; a copy that can not be made stops everything."""
        settings, copies = self.settings, dict[str, Path]()
        for server in stream.holders:
            try:
                store = settings.stores[server]
                if store.startswith("http"):
                    token = Path(settings.token_file).read_text().strip()
                    files.fetch(store, token, stream.account, stream.name, folder / server)
                    alone.stand_alone(folder / server / "jetstream")
                    copies[server] = folder / server
                else:
                    copies[server] = alone.secure(Path(store), folder / server, stream.account, stream.name)
            except (OSError, KeyError, tarfile.TarError, alone.NotACopy) as error:
                raise CannotFinish(f"the copy of {server} was not secured: {error!r}") from error
        return copies

    async def hold(self, client: Client) -> int:
        """Hold the gate and remember how it stood; the sequence of the hold."""
        settings = self.settings
        found = await mend.last(client, settings.gate_stream, settings.gate_subject)
        if found is not None and not found.data.startswith(HELD):
            self.held_gate = found
        answer = json.loads(
            (await client.request(settings.gate_subject, HELD + f" since {stamp()}".encode(), timeout=mend.API_S)).data
        )
        if "error" in answer:
            raise CannotFinish(f"the gate was not held: {answer['error']}")
        await asyncio.sleep(SETTLE_S)
        return int(answer["seq"])

    async def open(self, client: Client, gate: mend.Record | None) -> bool:
        """Open the gate as it stood when it said the records are open; whether it is open now."""
        settings, was = self.settings, gate or self.held_gate
        now = await mend.last(client, settings.gate_stream, settings.gate_subject)
        if now is not None and not now.data.startswith(HELD):
            return now.data.decode().split()[:1] == [OPEN]
        if was is None or was.data.decode().split()[:1] != [OPEN]:
            return False
        answer = json.loads(
            (
                await client.request(settings.gate_subject, was.data, timeout=mend.API_S, headers=was.headers or None)
            ).data
        )
        return "error" not in answer

    async def fill(self, client: Client, name: str, upto: int) -> int:
        """Raise the stream's last sequence to `upto` with records that end by themselves after a second, so no record
        written from now on gets a sequence a lost one had. Left alone when the stream gives its records no lifetime."""
        info = await mend.ask(client, f"STREAM.INFO.{name}")
        gap = upto - info["state"]["last_seq"]
        if gap <= 0 or gap > MOST_FILL or not info["config"].get("allow_msg_ttl"):
            return 0
        subject = info["config"]["subjects"][0].replace(">", FILLER).replace("*", FILLER)
        for start in range(0, gap, mend.AT_ONCE):
            sends = [
                client.request(subject, b"", timeout=mend.API_S, headers={mend.TTL: "1s"})
                for _ in range(min(mend.AT_ONCE, gap - start))
            ]
            await asyncio.gather(*sends)
        return gap

    async def anew(self, client: Client, name: str, above: int, outcome: Outcome) -> None:
        """A stream the servers made anew starts above every sequence a copy held, and holds nothing from before."""
        try:
            await mend.ask(client, f"STREAM.PURGE.{name}", {"seq": above + 1})
        except mend.Refused as error:
            outcome.notes.append(f"the sequences start again below {above}: {error}")

    async def repair(self, client: Client, stream: watch.Stream) -> Outcome:
        settings, began = self.settings, time.monotonic()
        outcome = Outcome(stream.name, stamp())
        folder = settings.rescue / stream.name / outcome.began
        self.note(stream.name, "seen", {"copies": [asdict(one) for one in stream.copies]})
        if stream.name != settings.gate_stream:
            await self.hold(client)
        copies = await asyncio.to_thread(self.secure, stream, folder)
        self.note(stream.name, "secured", {"folder": str(folder), "servers": sorted(copies)})
        with ExitStack() as running:
            readers = dict[str, Client]()
            helds = dict[str, alone.Held]()
            try:
                for server, copy in copies.items():
                    url = running.enter_context(alone.opened(copy, settings.binary, stream.account))
                    readers[server] = await to_copy(url)
                    helds[server] = await alone.held(readers[server], stream.name)
                    outcome.copies[server] = {
                        "first": helds[server].first,
                        "last": helds[server].last,
                        "subjects": len(helds[server].subjects),
                    }
                wanted = mend.newest(helds)
                top = max([*(one.last for one in helds.values()), *(one.last for one in stream.copies)])
                self.note(stream.name, "read", {"copies": outcome.copies, "subjects": len(wanted)})
                led = await lead.lead(client, settings.monitors, stream)
                outcome.leader, outcome.taken_out, outcome.kept = led.leader, led.taken_out, led.kept
                self.note(stream.name, "led", {"leader": led.leader, "taken_out": led.taken_out, "kept": led.kept})
                stands = [
                    one.server
                    for one in stream.copies
                    if not one.waiting and one.server in helds and helds[one.server].last > 0
                ]
                outcome.floor = min((helds[server].last for server in stands), default=0) if led.kept else 0
                void = 0
                if not led.kept:
                    await self.anew(client, stream.name, top, outcome)
                if stream.name == settings.gate_stream:
                    held_at = await self.hold(client)
                    void = 0 if led.kept else held_at
                outcome.filled = await self.fill(client, stream.name, top) if led.kept else 0
                floor = mend.Floor(outcome.floor, void)
                live = await alone.held(client, stream.name)
                left = frozenset({settings.gate_subject})
                lack = mend.lacking(wanted, live, floor, left)
                done = await mend.write_back(client, readers, stream.name, lack)
                outcome.written, outcome.raced = len(done.written), len(done.raced)
                lost = await mend.missing(
                    client, stream.name, wanted, await alone.held(client, stream.name), floor, done, left
                )
                if lost:
                    raise CannotFinish(f"{len(lost)} records of the copies are not in the stream, the first {lost[:5]}")
                if stream.name == settings.gate_stream and settings.gate_subject in wanted:
                    sequence, server = wanted[settings.gate_subject]
                    self.held_gate = await mend.at(readers[server], stream.name, sequence)
            finally:
                for reader in readers.values():
                    await reader.close()
        outcome.seconds = round(time.monotonic() - began, 1)
        self.note(
            stream.name,
            "mended",
            {key: value for key, value in asdict(outcome).items() if key not in ("stream", "copies")},
        )
        return outcome

    def prune(self, name: str) -> None:
        """Keep the secured copies of the last runs of a stream; older ones go once a later repair ended well."""
        runs = sorted(one for one in (self.settings.rescue / name).iterdir() if one.is_dir())
        for old in runs[:-KEPT_RUNS]:
            shutil.rmtree(old)

    def stopped(self, name: str) -> bool:
        return (self.settings.rescue / name / STOPPED).exists()

    async def tick(self, client: Client, now: float) -> list[Outcome]:
        """One look at the servers and, when a kept stream has waited long enough without a leader, its repair."""
        settings = self.settings
        view = await asyncio.to_thread(watch.read, settings.monitors)
        down = [
            view.streams[name] for name in settings.streams if name in view.streams and not view.streams[name].leader
        ]
        self.since = {one.name: self.since.get(one.name, now) for one in down}
        whole = not view.silent and bool(view.meta_leader)
        due = [
            one
            for one in down
            if whole and now - self.since[one.name] >= settings.leaderless_s and not self.stopped(one.name)
        ]
        if settings.gate_stream in {one.name for one in down} - {one.name for one in due}:
            due = []
        outcomes = list[Outcome]()
        for stream in sorted(due, key=lambda one: one.name != settings.gate_stream):
            try:
                outcomes.append(await self.repair(client, stream))
                self.prune(stream.name)
            except (CannotFinish, mend.Refused, alone.NotACopy, NatsError, OSError) as error:
                (settings.rescue / stream.name).mkdir(parents=True, exist_ok=True)
                (settings.rescue / stream.name / STOPPED).write_text(json.dumps({"at": stamp(), "why": repr(error)}))
                self.note(stream.name, "stopped", {"why": repr(error), "alert": True})
        if due and len(outcomes) == len(due) and not any(self.stopped(name) for name in settings.streams):
            opened = await self.open(client, None)
            self.note(settings.gate_stream, "opened" if opened else "left held", {"alert": not opened})
        if not down and settings.lead_on:
            for name in settings.streams:
                if name in view.streams and view.streams[name].leader not in ("", settings.lead_on):
                    if await lead.hand(client, settings.monitors, name, settings.lead_on):
                        self.note(name, "lead handed", {"leader": settings.lead_on})
        return outcomes


async def run(settings: Settings, tell: Callable[[dict[str, Any]], None] = print) -> None:
    keeper = Keeper(settings, tell)
    client = Client()
    await client.connect(settings.url, max_reconnect_attempts=-1, reconnect_time_wait=1, **settings.connect)
    try:
        while True:
            await keeper.tick(client, time.monotonic())
            try:
                await scheduled_wait(settings.tick_s)
            except (OSError, ValueError, RuntimeError) as error:
                tell({"step": "the wait of the scheduler failed", "why": repr(error)})
                await asyncio.sleep(settings.tick_s)
    finally:
        await client.close()
