"""The keeper's loop: sees a stream of the swarm without a leader and brings it back, always by the same steps.

1. A kept stream has had no leader for `leaderless_s` while every server answers and the metadata has a leader.
2. Every copy of it is secured: the stream's folder of each server that holds one is copied into the rescue folder.
3. Each secured copy is read by a lone server; for every subject the record with the highest sequence counts.
4. The waiting copies are taken out of the group, one at a time, until the stream leads. Servers with no other
   server to make a copy anew on let them go once the stream is set to one copy; it is set back when it leads.
5. The gate of the swarm is held, so no process works on records that are still being written back.
6. What the leading stream lacks is written back from the copies, then every subject of the copies is read back.
7. Only when nothing is missing the gate is opened again as the copies held it.
8. The lines of the repair are left on the key beside the gate, where the hub's outage watch reads them.

A step that fails stops the repair: the copies stay in the rescue folder, the gate stays held, the journal says where
it stopped, and nothing is tried again for that stream until `stopped.json` is removed from its rescue folder.
"""

import asyncio
import base64
import json
import os
import shutil
import tarfile
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

from nats.aio.client import Client
from nats.errors import Error as NatsError

from scripts.events.config import URL_ENV, BusConfig
from scripts.events.nats import auth_options, connection_name
from scripts.ntfy import ntfy
from scripts.scheduler.process_timer import async_wait as scheduled_wait
from scripts.stream_keeper import alone, files, lead, mend, rights, watch

HELD = b"held by the stream keeper"
OPEN = "records"
KEEPS = "every stream with more than one copy"
HISTORY = "the stream keeps more than one record a subject and the keeper's steps keep only the newest of each"
RIGHTS = "the keeper's login may not publish on every subject a repair of the stream asks"
RIGHTS_SHORT, RIGHTS_UNREAD = "rights short", "rights unread"
MOST_OWED = 50
LEFT_OUT = "alert lines left out"
FOR_GOOD = ("HTTP Error 400", "HTTP Error 413")
KNOWN = "kept.json"
LOOKS = "looks.json"
UNSEEN = "copies out of sight"
SHORT = "short of the newest copy"
TOO_LARGE = "too large to repair"
CGROUP = Path("/sys/fs/cgroup/memory.max")
ROOM_BASE, ROOM_PER_KEY, ROOM_PER_RECORD = 256 << 20, 1800, 2400
SETTLE_S = 2.0
CLOCKS_S = 5.0
NO_OWN_LOG: tuple[frozenset[int], frozenset[int]] = (frozenset(), frozenset())
AGAIN_S = 1.0
MOST_FILL = 200_000
KEPT_RUNS = 2
FILLER = "_keeper_fill"
STOPPED = "stopped.json"
GATE = "gate.json"
REPAIR_STEPS = ("seen", "begun", "lowered", "raised", "led", "mended", "stopped")
CHANGING = ("begun", "lowered", "raised", "led")
MEND_TRIES, MEND_PAUSE_S = 5, 3.0
MACHINE_ENV = "AGENTIHOOKS_KEEPER_MACHINE"
RECORD_OWED = "record.owed"
RECORDED = (*REPAIR_STEPS, "own log", "opened")
UNSAID = ("at", "stream", "step", "alert", "folder", "copies")
MOST_RECORDED, MOST_CHARS, RECORD_S = 100, 300, 5.0


@dataclass(frozen=True)
class Settings:
    """`stores` names for every server the folder that holds its `jetstream`, or the url of the file server beside it,
    which then wants the token of `token_file`; `lead_on` the server that should lead the streams `streams` names,
    none when empty. What the keeper keeps is every stream with more than one copy, whatever `streams` names. A
    keeper with `look_only` writes down what it would repair and changes nothing. A keeper with `mends_history`
    writes back every record a stream with a history lacks, not only the newest of each subject; without it such a
    stream is refused. `alert_url` is the topic address that takes the line of its start and its alert lines, none
    when empty. `memory` is the bytes the keeper may hold, read from its control group when the settings name none
    and 0 when nothing says so: a stream of one record a key whose repair needs more is told as too large.
    `record_subject` is the key beside the gate that takes the lines of a repair once the gate is open."""

    url: str
    monitors: Mapping[str, str]
    stores: Mapping[str, str]
    rescue: Path
    binary: str
    streams: tuple[str, ...] = ()
    gate_stream: str = "KV_swarm-records"
    gate_subject: str = "$KV.swarm-records._gate"
    record_subject: str = "$KV.swarm-records._keeper"
    leaderless_s: float = 20.0
    tick_s: float = 5.0
    lead_on: str = ""
    token_file: str = ""
    look_only: bool = False
    mends_history: bool = False
    memory: int = 0
    machine: str = ""
    alert_url: str = ""
    befores: Mapping[str, str] = field(default_factory=dict[str, str])
    connect: Mapping[str, Any] = field(default_factory=dict[str, Any])

    @classmethod
    def load(cls, path: Path, environ: Mapping[str, str] = os.environ) -> "Settings":
        held: dict[str, Any] = json.loads(path.read_text())
        held.setdefault("machine", environ.get(MACHINE_ENV, ""))
        held.setdefault("memory", room())
        if "url" not in held:
            bus = BusConfig.from_environ(environ)
            if not bus.url:
                raise ValueError(f"{path} names no url and the environment no {URL_ENV}")
            held |= {"url": bus.url, "connect": {**held.get("connect", {}), **auth_options(bus.credentials)}}
        rest: dict[str, Any] = {key: value for key, value in held.items() if key not in ("rescue", "streams")}
        return cls(rescue=Path(held["rescue"]), streams=tuple(held.get("streams", ())), **rest)


def kept(view: watch.View) -> list[watch.Stream]:
    return sorted((one for one in view.streams.values() if one.wanted > 1), key=lambda one: one.name)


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


def floor_of(led: lead.Led, lasts: Mapping[str, int]) -> int:
    """The last sequence the copy that leads held when it was secured, 0 for a stream the servers made anew. A leader
    whose copy was not secured has no floor, and the repair can not go on."""
    if not led.kept:
        return 0
    if led.leader not in lasts:
        raise CannotFinish(f"{led.leader} leads and no copy of it was secured")
    return lasts[led.leader]


def room(said: Path = CGROUP) -> int:
    """The bytes this process may hold by its control group, 0 when nothing says so."""
    try:
        held = said.read_text().strip()
    except OSError:
        return 0
    return int(held) if held.isdigit() else 0


def needs(stream: watch.Stream) -> tuple[int, int]:
    """The records the largest copy of a stream in sight holds, its keys for a stream of one record a key, and the
    bytes a repair of it needs; none of either for a stream with no copy in sight."""
    if not stream.copies:
        return 0, 0
    keys = max(one.messages for one in stream.copies)
    return keys, ROOM_BASE + keys * (ROOM_PER_RECORD if stream.history else ROOM_PER_KEY)


def in_words(value: Any) -> str:
    """A value of a journal line in few words: yes or no, the items of a list side by side, a mapping as its keys
    and values, anything else as it reads."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Mapping):
        return " ".join(f"{key} {in_words(one)}" for key, one in cast(Mapping[Any, Any], value).items())
    if isinstance(value, list | tuple):
        return " ".join(in_words(one) for one in cast(Iterable[Any], value))
    return str(value)


class Keeper:
    def __init__(self, settings: Settings, tell: Callable[[dict[str, Any]], None] = lambda _: None) -> None:
        self.settings, self.tell = settings, tell
        self.since, self.unready = dict[str, float](), dict[str, float]()
        self.said = dict[str, str]()
        self.failed, self.changed, self.looked = "", False, False
        self.first_look, self.look_count, self.unkept = "", 0, ""
        self.settled_at, self.unanswered = set[str](), dict[str, str]()
        self.amiss, self.named = dict[tuple[str, str], float](), set[tuple[str, str]]()
        self.allowed: list[str] | None = None
        self.rights_for: frozenset[str] | None = None
        self.denied, self.rights_again, self.unread = list[str](), 0.0, False
        self.owed, self.left_out, self.unsent, self.unleft = deque[dict[str, Any]](), 0, "", ""
        self.owes = asyncio.Event()
        settings.rescue.mkdir(parents=True, exist_ok=True)
        self.known = self.recalled()
        self.held_gate = self.remembered()
        for name, step in self.unfinished().items():
            self.stop(name, f"the keeper ended in the middle of a repair, after the step {step}")

    def remembered(self) -> mend.Record | None:
        """The gate as it stood before a hold that no opening followed, kept in the rescue folder."""
        try:
            kept = json.loads((self.settings.rescue / GATE).read_text())
        except FileNotFoundError:
            return None
        return mend.Record(kept["subject"], kept["headers"], base64.b64decode(kept["data"]))

    def remember(self, gate: mend.Record) -> None:
        self.held_gate = gate
        kept = {"subject": gate.subject, "headers": gate.headers, "data": base64.b64encode(gate.data).decode()}
        (self.settings.rescue / GATE).write_text(json.dumps(kept))

    def journal(self) -> list[dict[str, Any]]:
        """The lines of the journal; one that was cut off while it was written is left out."""
        found = list[dict[str, Any]]()
        try:
            lines = (self.settings.rescue / "journal.jsonl").read_text().splitlines()
        except FileNotFoundError:
            return found
        for line in lines:
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
        return found

    def unfinished(self) -> dict[str, str]:
        """The step the journal ends on for every kept stream whose last repair had begun to take copies out and
        neither ended well nor stopped. A line that was cut off while it was written is no step."""
        last = {said["stream"]: said["step"] for said in self.journal() if said.get("step") in REPAIR_STEPS}
        return {name: step for name, step in last.items() if step in CHANGING and not self.stopped(name)}

    def record(self) -> list[dict[str, str]]:
        """The newest lines of the journal that tell a repair of a stream: its steps, the leader's own log, the
        opening and every alert line, each with the hour, the stream, the step and the rest in few words."""
        found = list[dict[str, str]]()
        for said in self.journal():
            if not said.get("stream") or not (said.get("step") in RECORDED or said.get("alert")):
                continue
            rest = [(key.replace("_", " "), in_words(value)) for key, value in said.items() if key not in UNSAID]
            details = ", ".join(f"{key} {words}" for key, words in rest if words)[:MOST_CHARS]
            told = {"at": str(said.get("at", "")), "stream": str(said["stream"]), "step": str(said["step"])}
            found.append(told | {"details": details})
        return found[-MOST_RECORDED:]

    async def leave(self, client: Client) -> bool:
        """Write the record on the key beside the gate; whether the servers took it. One they do not take stays owed
        and is written down once for each reason."""
        settings = self.settings
        try:
            body = json.dumps(self.record()).encode()
            answer = json.loads((await client.request(settings.record_subject, body, timeout=RECORD_S)).data)
            why = str(answer["error"]) if "error" in answer else ""
        except (NatsError, OSError, ValueError) as error:
            why = repr(error)
        if why:
            if why != self.unleft:
                self.unleft = why
                self.note(settings.gate_stream, "record not written", {"why": why})
            return False
        self.unleft = ""
        (settings.rescue / RECORD_OWED).unlink(missing_ok=True)
        return True

    def stop(self, name: str, why: str) -> None:
        """Stop for this stream: everything stays as it is, and nothing is tried again until the marker is removed."""
        (self.settings.rescue / name).mkdir(parents=True, exist_ok=True)
        (self.settings.rescue / name / STOPPED).write_text(json.dumps({"at": stamp(), "why": why}))
        self.note(name, "stopped", {"why": why, "alert": True})

    def note(self, stream: str, step: str, said: Mapping[str, Any] | None = None) -> None:
        """One line of the journal, also handed to `tell`; it starts on a line of its own though the line before it
        was cut off."""
        line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "stream": stream, "step": step, **(said or {})}
        with (self.settings.rescue / "journal.jsonl").open("ab+") as journal:
            if journal.tell():
                journal.seek(-1, os.SEEK_END)
                if journal.read(1) != b"\n":
                    journal.write(b"\n")
            journal.write((json.dumps(line) + "\n").encode())
        if self.settings.alert_url and (line.get("alert") or step == "started"):
            if len(self.owed) == MOST_OWED:
                self.owed.popleft()
                self.left_out += 1
            self.owed.append(line)
            self.owes.set()
        self.tell(line)

    async def post(self, stream: str, step: str, said: Mapping[str, Any]) -> str:
        title = " ".join(part for part in ("Stream keeper:", step, stream) if part).encode("ascii", "replace").decode()
        return await asyncio.to_thread(
            ntfy, self.settings.alert_url, title, json.dumps(said), os.environ, watch.DIRECT.open
        )

    async def deliver(self) -> None:
        """Send what the topic is owed, the oldest first. A line the topic does not take stays for a later try; one
        it refuses for good is written down and left, so it holds no later line back."""
        while self.owed or self.left_out:
            count, line = self.left_out, self.owed[0] if self.owed else {}
            if count:
                why = await self.post("", LEFT_OUT, {"at": stamp(), "count": count})
            else:
                said = {key: value for key, value in line.items() if key not in ("stream", "step", "alert")}
                why = await self.post(line["stream"], line["step"], said)
            for_good = not count and any(mark in why for mark in FOR_GOOD)
            if why and not for_good:
                if why != self.unsent:
                    self.unsent = why
                    self.note("", "alert not sent", {"why": why, "waiting": len(self.owed)})
                return
            if count:
                self.left_out -= count
                self.note("", LEFT_OUT, {"count": count})
                continue
            if self.owed and self.owed[0] is line:
                self.owed.popleft()
            if for_good:
                self.note(line["stream"], "alert refused", {"why": why, "of": line["step"]})
        if self.unsent:
            self.unsent = ""
            self.note("", "alerts sent")

    async def sends(self) -> None:
        """Send whenever a line is owed, beside the looks; each look asks again for what the topic did not take."""
        while True:
            await self.owes.wait()
            self.owes.clear()
            try:
                await self.deliver()
            except Exception as error:
                self.tell({"step": "the alert lines were not sent", "why": repr(error)})

    def recalled(self) -> dict[str, int]:
        try:
            found: dict[str, int] = json.loads((self.settings.rescue / KNOWN).read_text())
        except (FileNotFoundError, ValueError):
            return {}
        return found

    def before(self) -> dict[str, Any]:
        kept = self.settings.rescue / LOOKS
        try:
            text = kept.read_text()
        except FileNotFoundError:
            return {}
        kept.unlink()
        try:
            found: dict[str, Any] = json.loads(text)
        except ValueError:
            return {}
        return found

    def look_kept(self) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        self.first_look, self.look_count = self.first_look or now, self.look_count + 1
        fresh = self.settings.rescue / f"{LOOKS}.new"
        try:
            fresh.write_text(json.dumps({"first": self.first_look, "last": now, "count": self.look_count}))
            fresh.replace(self.settings.rescue / LOOKS)
        except OSError as error:
            if repr(error) != self.unkept:
                self.unkept = repr(error)
                self.tell({"step": "look not kept", "why": self.unkept})
            return
        self.unkept = ""

    def secure(self, stream: watch.Stream, folder: Path) -> dict[str, Path]:
        """Copy the stream's folder of every server that holds a copy; a copy that can not be made stops everything.
        A waiting copy is read as it stood before its server started, once for every copy kept from before a start:
        at its start the server deleted what its snapshot names. A standing copy, and a waiting one with none kept,
        is read as it stands."""
        settings, copies = self.settings, dict[str, Path]()
        for copy in stream.copies:
            server = copy.server
            try:
                store = settings.stores[server]
                kept = files.kept(Path(settings.befores[server])) if copy.waiting and server in settings.befores else []
                before = [one for one in kept if files.folder(one, stream.account, stream.name)]
                if store.startswith("http"):
                    token = Path(settings.token_file).read_text().strip()
                    named = files.kept_at(store, token, stream.account, stream.name) if copy.waiting else []
                    for stamp in named or [""]:
                        name = f"{server}@{stamp}" if stamp else server
                        files.fetch(store, token, stream.account, stream.name, folder / name, stamp)
                        alone.stand_alone(folder / name / "jetstream")
                        copies[name] = folder / name
                for one in before:
                    name = f"{server}@{one.name}"
                    copies[name] = alone.secure(one, folder / name, stream.account, stream.name)
                if not before and not store.startswith("http"):
                    copies[server] = alone.secure(Path(store), folder / server, stream.account, stream.name)
            except (OSError, KeyError, ValueError, tarfile.TarError, alone.NotACopy) as error:
                raise CannotFinish(f"the copy of {server} was not secured: {error!r}") from error
        return copies

    def settled(self) -> None:
        """Every kept stream leads and nothing waits for a hand: only the newest copy from before a start stays, in
        the folders the keeper reads itself and on every file server. A file server is told once; one that gives no
        answer is written down once and told again at the next look."""
        for into in self.settings.befores.values():
            files.prune(Path(into))
        for store in self.settings.stores.values():
            if not store.startswith("http") or store in self.settled_at:
                continue
            try:
                files.settle(store, Path(self.settings.token_file).read_text().strip())
            except OSError as error:
                if self.unanswered.get(store) != repr(error):
                    self.unanswered[store] = repr(error)
                    self.note("", "file server not told", {"store": store, "why": repr(error)})
                continue
            self.unanswered.pop(store, None)
            self.settled_at.add(store)

    async def hold(self, client: Client) -> int:
        """Hold the gate and remember how it stood; the sequence of the hold."""
        settings = self.settings
        found = await mend.last(client, settings.gate_stream, settings.gate_subject)
        if found is not None and not found.data.startswith(HELD):
            self.remember(found)
        answer = json.loads(
            (await client.request(settings.gate_subject, HELD + f" since {stamp()}".encode(), timeout=mend.API_S)).data
        )
        if "error" in answer:
            raise CannotFinish(f"the gate was not held: {answer['error']}")
        await asyncio.sleep(SETTLE_S)
        return int(answer["seq"])

    async def open(self, client: Client) -> bool:
        """Open the gate as it stood when it said the records are open; whether it is open now. From then on the
        record of the repair is owed, before the held gate is forgotten, so a keeper that ends here still leaves it."""
        settings, was = self.settings, self.held_gate
        now = await mend.last(client, settings.gate_stream, settings.gate_subject)
        if now is None or now.data.startswith(HELD):
            if was is None or was.data.decode().split()[:1] != [OPEN]:
                return False
            headers = {key: value for key, value in was.headers.items() if not key.startswith(mend.STEERS)}
            answer = json.loads(
                (
                    await client.request(settings.gate_subject, was.data, timeout=mend.API_S, headers=headers or None)
                ).data
            )
            if "error" in answer:
                return False
        elif now.data.decode().split()[:1] != [OPEN]:
            return False
        self.held_gate = None
        (settings.rescue / RECORD_OWED).touch()
        (settings.rescue / GATE).unlink(missing_ok=True)
        return True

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
            await mend.together(sends)
        return gap

    async def anew(self, client: Client, name: str, above: int) -> None:
        """A stream the servers made anew starts above every sequence a copy held, and holds nothing from before; a
        refusal stops the repair, since a new record would take the sequence of a lost one."""
        await mend.ask(client, f"STREAM.PURGE.{name}", {"seq": above + 1})

    async def tail(
        self, client: Client, stream: watch.Stream, copies: Mapping[str, Path], lasts: Mapping[str, int], floor: int
    ) -> tuple[frozenset[int], frozenset[int]]:
        """The records above the floor that the leader committed from its own log once it led: a copy that becomes
        the leader counts the entries it had taken and not yet counted when it was secured. One that the newest
        copy holds as the same record at the same sequence is such a record whatever hour it carries. Any other the
        servers stored no later than the last record of the newest copy, and a write after the return later, which
        counts only while the servers' clocks agree with the keeper's own; else it is left as a write after the
        return. The gate and the keeper's own filling are no part of it. With them, the sequences from the floor to
        the last of these records at which the stream holds a record the newest copy does not: writes the leader
        took alone, which no other copy ever held. That span is the leader's own log, as long as what one server
        took before the others counted it."""
        name, left = stream.name, (self.settings.gate_subject,)
        shown = (await self.shown(client, name)).subjects
        above = sorted(
            at for subject, at in shown.items() if at > floor and subject not in left and FILLER not in subject
        )
        if not above:
            return NO_OWN_LOG
        newest = min(lasts, key=lambda one: (-lasts[one], one))
        async with self.reading(stream, copies[newest]) as reader:
            parted = await mend.apart(client, reader, name, above)
            own = set(above) - parted
            if parted and await self.clocks_agree(name, len(parted)):
                cut = await mend.ended(reader, name)
                for at in sorted(parted):
                    try:
                        if await mend.stored(client, name, at) <= cut:
                            own.add(at)
                    except mend.Refused:
                        continue
            between = [at for at in range(floor + 1, max(own, default=floor) + 1) if at not in above]
            apart = (parted & own) | await mend.apart(client, reader, name, between)
        self.note(name, "own log", {"records": len(own), "above": len(above), "newest": newest, "apart": len(apart)})
        return frozenset(own), apart

    async def clocks_agree(self, name: str, records: int) -> bool:
        """Whether the hour on a record can tell the leader's own log from a write after the return: every server
        names an hour on its page within `CLOCKS_S` of the keeper's own clock. When one does not, the journal says
        so with its alert and how many records of the stream the hour would have decided."""
        ahead = await asyncio.to_thread(watch.clocks, self.settings.monitors)
        if set(ahead) == set(self.settings.monitors) and all(abs(one) <= CLOCKS_S for one in ahead.values()):
            return True
        self.note(name, "clocks apart", {"ahead": ahead, "records": records, "alert": True})
        return False

    async def repair(self, client: Client, stream: watch.Stream) -> Outcome:
        """The steps of the module's head for one stream. Until the first copy is taken out nothing of the servers
        has changed, so a failure before that leaves no trace but its journal lines and is tried again."""
        settings, began = self.settings, time.monotonic()
        outcome = Outcome(stream.name, stamp())
        folder = settings.rescue / stream.name / outcome.began
        seen: dict[str, Any] = {
            "copies": [asdict(one) for one in stream.copies],
            "waiting": [one.server for one in stream.copies if one.waiting],
            "last": {one.server: one.last for one in stream.copies},
        }
        self.note(stream.name, "seen", seen)
        try:
            if stream.name != settings.gate_stream:
                await self.hold(client)
            copies = await asyncio.to_thread(self.secure, stream, folder)
            self.note(stream.name, "secured", {"folder": str(folder), "servers": sorted(copies)})
            wanted, gate = await self.read(stream, copies, outcome)
            lasts = {server: held["last"] for server, held in outcome.copies.items()}
            top = max([*lasts.values(), *(one.last for one in stream.copies)])
            self.note(stream.name, "read", {"copies": outcome.copies, "subjects": len(wanted)})
            self.note(stream.name, "begun")
            self.changed = True
            said = partial(self.note, stream.name)
            led = await lead.lead(client, settings.monitors, stream, said)
            outcome.leader, outcome.taken_out, outcome.kept = led.leader, led.taken_out, led.kept
            self.note(stream.name, "led", {"leader": led.leader, "taken_out": led.taken_out, "kept": led.kept})
            outcome.floor = floor_of(led, lasts)
            void = 0
            if not led.kept:
                await self.anew(client, stream.name, top)
            if stream.name == settings.gate_stream:
                held_at = await self.hold(client)
                void = 0 if led.kept else held_at
            outcome.filled = await self.fill(client, stream.name, top) if led.kept else 0
            own, apart = await self.tail(client, stream, copies, lasts, outcome.floor) if led.kept else NO_OWN_LOG
            floor = mend.Floor(outcome.floor, void, own, apart)
            if stream.history:
                newest = min(lasts, key=lambda one: (-lasts[one], one))
                async with self.reading(stream, copies[newest]) as reader:
                    mended = await self.written_back_history(client, reader, stream.name, floor, led.kept)
                outcome.written, outcome.raced = mended.written, len(mended.raced)
                outcome.notes = [f"newest copy {newest}", f"owed {mended.owed}"]
            else:
                done = await self.written_back(client, stream, copies, wanted, floor)
                outcome.written, outcome.raced = len(done.written), len(done.raced)
            if gate is not None and not gate.data.startswith(HELD):
                self.remember(gate)
        finally:
            if not self.changed:
                shutil.rmtree(folder, ignore_errors=True)
        outcome.seconds = round(time.monotonic() - began, 1)
        self.note(
            stream.name,
            "mended",
            {key: value for key, value in asdict(outcome).items() if key not in ("stream", "copies")},
        )
        return outcome

    @asynccontextmanager
    async def reading(self, stream: watch.Stream, copy: Path) -> AsyncGenerator[Client]:
        """A connection to a lone server on one secured copy. Both end with the block, so one copy is open at a
        time: every lone server holds the whole list of its stream in memory."""
        with alone.opened(copy, self.settings.binary, stream.account) as url:
            reader = await to_copy(url)
            try:
                yield reader
            finally:
                await reader.close()

    async def read(
        self, stream: watch.Stream, copies: Mapping[str, Path], outcome: Outcome
    ) -> tuple[dict[str, tuple[int, str]], mend.Record | None]:
        """List every secured copy, one after the other, and keep of them the newest record of every subject with
        the server whose copy holds it, and the gate as the newest copy of it holds it, none for a stream that is not
        the gate's. What each copy holds is written into the outcome."""
        settings, wanted = self.settings, dict[str, tuple[int, str]]()
        gate, gate_at = None, 0
        for server in sorted(copies):
            async with self.reading(stream, copies[server]) as reader:
                held = await alone.held(reader, stream.name, partial(self.note, stream.name))
                outcome.copies[server] = {
                    "first": held.first,
                    "last": held.last,
                    "subjects": len(held.subjects),
                    "messages": held.messages,
                }
                at = held.subjects.get(settings.gate_subject, 0) if stream.name == settings.gate_stream else 0
                if at > gate_at:
                    gate, gate_at = await mend.at(reader, stream.name, at), at
                mend.take(wanted, server, held.subjects)
        return wanted, gate

    async def written_back(
        self,
        client: Client,
        stream: watch.Stream,
        copies: Mapping[str, Path],
        wanted: Mapping[str, tuple[int, str]],
        floor: mend.Floor,
    ) -> mend.Mended:
        """Write back what the stream lacks and read every subject of the copies back; servers that refuse or do
        not answer, and a lone server that does not start, are asked again after a pause, a record that stays
        missing stops the repair."""
        name, left, said = stream.name, frozenset({self.settings.gate_subject}), partial(self.note, stream.name)
        for tries_left in range(MEND_TRIES - 1, -1, -1):
            try:
                lack = mend.lacking(wanted, await alone.held(client, name, said), floor, left)
                done = await self.from_copies(client, stream, copies, lack)
                shown = await alone.held(client, name, said)
                lost = await mend.missing(client, name, wanted, shown, floor, done, left)
            except (mend.Refused, NatsError, OSError, alone.NotACopy) as error:
                if not tries_left:
                    raise
                self.note(name, "mending again", {"why": repr(error)})
                await asyncio.sleep(MEND_PAUSE_S)
                continue
            if lost:
                raise CannotFinish(f"{len(lost)} records of the copies are not in the stream, the first {lost[:5]}")
            return done
        raise CannotFinish("the records were not written back")

    async def from_copies(
        self,
        client: Client,
        stream: watch.Stream,
        copies: Mapping[str, Path],
        lack: Mapping[str, tuple[int, str, int]],
    ) -> mend.Mended:
        """Write every lacking record from the copy that holds it, with one copy open at a time and only the copies
        that hold a lacking record, in the order of their servers."""
        done = mend.Mended()
        for server in sorted({found[1] for found in lack.values()}):
            mine = {subject: found for subject, found in lack.items() if found[1] == server}
            async with self.reading(stream, copies[server]) as reader:
                done.add(await mend.write_back(client, {server: reader}, stream.name, mine))
        return done

    async def written_back_history(
        self, client: Client, copy: Client, name: str, floor: mend.Floor, kept: bool
    ) -> mend.HistoryMended:
        """Write back from the newest copy every record a stream with a history lacks, in order and never its gate,
        and read every wave back before the next one is written; a record that does not read the same, or is missing
        without a lifetime, stops the repair. Where the stream then holds fewer records of a subject than the newest
        copy, since the leading copy lost one below a newer one that can not take its place again, an alert line
        says so and the repair goes on."""
        rows = await alone.rows(copy, name, partial(self.note, name))
        shown = (await self.shown(client, name)).subjects
        left = frozenset({self.settings.gate_subject})
        raced = {subject for subject, sequence in shown.items() if floor.newer(sequence)}
        owed = mend.owed(rows, shown, raced, kept, left, floor.apart)
        done, last = mend.HistoryMended(len(owed), 0, raced), dict(shown)
        for wave in mend.waves(owed):
            written = await mend.write_wave(client, copy, name, wave, last, raced, (MEND_TRIES, MEND_PAUSE_S))
            lost = await mend.missing_history(client, name, written)
            if lost:
                raise CannotFinish(f"{len(lost)} records written back do not read back the same, the first {lost[:5]}")
            done.written += len(written)
        done.short = mend.short(rows, await mend.counts(client, name), left | raced)
        if done.short:
            told = {"records": sum(done.short.values()), "subjects": len(done.short), "first": sorted(done.short)[:5]}
            self.note(name, SHORT, told | {"alert": True})
        return done

    async def shown(self, client: Client, name: str) -> alone.Held:
        """What the stream holds now. Servers that refuse or do not answer, and a list that stayed short, are asked
        again after a pause, MEND_TRIES times in all; the last failure is passed on."""
        said = partial(self.note, name)
        for _ in range(MEND_TRIES - 1):
            try:
                return await alone.held(client, name, said)
            except (mend.Refused, NatsError, OSError) as error:
                self.note(name, "mending again", {"why": repr(error)})
                await asyncio.sleep(MEND_PAUSE_S)
        return await alone.held(client, name, said)

    def prune(self, name: str) -> None:
        """Keep the secured copies of the last runs of a stream; older ones go once a later repair ended well."""
        runs = sorted(one for one in (self.settings.rescue / name).iterdir() if one.is_dir())
        for old in runs[:-KEPT_RUNS]:
            shutil.rmtree(old)

    def stopped(self, name: str) -> bool:
        return (self.settings.rescue / name / STOPPED).exists()

    def due(self, view: watch.View, now: float) -> tuple[list[watch.Stream], list[watch.Stream]]:
        """The kept streams without a leader, and those of them to repair now, the gate's stream first: without a
        leader for long enough while the metadata led and every copy was in sight. A stream that waits as long for
        a copy no server shows is named once with its alert and left alone: that copy may be the newest."""
        settings = self.settings
        down = [one for one in kept(view) if not one.leader]
        ready = {one.name for one in down if view.meta_leader and len(one.copies) >= one.wanted}
        self.since = {name: self.since.get(name, now) for name in ready}
        self.unready = {one.name: self.unready.get(one.name, now) for one in down if one.name not in ready}
        for name in sorted(self.unready):
            if now - self.unready[name] >= settings.leaderless_s and self.told_once(name, "waits"):
                self.note(name, "waits", {"silent": list(view.silent), "alert": True})
        self.said = {key: why for key, why in self.said.items() if key in {one.name for one in down}}
        due = [
            one
            for one in down
            if one.name in ready and now - self.since[one.name] >= settings.leaderless_s and not self.stopped(one.name)
        ]
        if settings.gate_stream in {one.name for one in down} - {one.name for one in due}:
            due = []
        return down, sorted(due, key=lambda one: one.name != settings.gate_stream)

    def outgrows(self, stream: watch.Stream) -> bool:
        """Whether a repair of a stream needs more memory than the keeper may hold."""
        return 0 < self.settings.memory < needs(stream)[1]

    async def own(self, client: Client, view: watch.View, now: float) -> None:
        """Ask the servers for the rights of the keeper's own login when the streams it keeps change. The play
        signs its login from the keeper's own list, so only this ask sees a login of the live servers that lacks
        a subject. When no answer comes the journal says so once with its alert for as long as it lasts, nothing
        is refused for it and the ask goes out again once `leaderless_s` have passed, the wait a stream without
        a leader has before it is due, so one answer that did not come leaves no repair without a second ask.
        An answer is told on the log as `rights read`, with the kept streams and those the login is short for."""
        names = frozenset(one.name for one in kept(view))
        if names == self.rights_for and (self.allowed is not None or now < self.rights_again):
            return
        self.rights_for, self.rights_again = names, now + self.settings.leaderless_s
        try:
            (self.allowed, self.denied), self.unread = await mend.own(client), False
        except mend.Refused as error:
            self.allowed = None
            if not self.unread:
                self.unread = True
                self.note("", RIGHTS_UNREAD, {"why": str(error), "alert": True})
            return
        short = sum(1 for one in kept(view) if self.lacks(one))
        self.tell({"step": "rights read", "streams": len(names), "short": short})

    def lacks(self, stream: watch.Stream) -> list[str]:
        """The subjects a repair of the stream publishes on that the login's rights, as last read, do not cover or
        deny; none for a stream that is refused for its history and none while the rights are unread."""
        if self.allowed is None or (stream.history and not self.settings.mends_history):
            return []
        subjects = [str(one) for one in stream.settings.get("subjects") or ()]
        return rights.lacking(self.allowed, {stream.name: subjects}, self.denied).get(stream.name, [])

    async def tried(self, client: Client, stream: watch.Stream) -> Outcome | None:
        """One repair. A failure before a copy was taken out is told and tried again after the same wait; one after
        it stops the stream. A stream that keeps a history is refused unless the settings ask to mend it: the steps
        would otherwise drop its older records. A stream of one record a key that needs more memory than the keeper
        may hold is refused too: its repair would end in the middle of its writes, with the gate held."""
        if stream.history:
            if not self.settings.mends_history:
                if self.told_once(stream.name, "refused"):
                    self.note(stream.name, "refused", {"why": HISTORY, "alert": True})
                return None
        if self.outgrows(stream):
            if self.told_once(stream.name, "refused"):
                self.note(stream.name, "refused", {"why": TOO_LARGE, "alert": True})
            return None
        lacks = self.lacks(stream)
        if lacks:
            if self.told_once(stream.name, "refused"):
                short = {"why": RIGHTS, "lacks": len(lacks), "first": lacks[0], "alert": True}
                self.note(stream.name, "refused", short)
            return None
        self.changed = False
        try:
            outcome = await self.repair(client, stream)
            self.prune(stream.name)
            return outcome
        except Exception as error:
            if self.changed:
                self.stop(stream.name, repr(error))
            elif self.told_once(stream.name, repr(error)):
                self.note(stream.name, "not begun", {"why": repr(error), "alert": True})
            self.since.pop(stream.name, None)
            return None

    def halted(self) -> bool:
        return any(self.settings.rescue.glob(f"*/{STOPPED}"))

    def findings(self, view: watch.View, now: float) -> None:
        """What is amiss beside a stream without a leader, each written down once with its alert after `leaderless_s`,
        by its step and the server or stream it names. A kept stream that no page shows while a server is silent is
        remembered, across the keeper's own start too, and named: its every copy may be on the silent servers."""
        seen = {one.name: one.wanted for one in kept(view)}
        known = self.known | seen if view.silent else seen
        if known != self.known:
            self.known = known
            (self.settings.rescue / KNOWN).write_text(json.dumps(known))
        out = list(view.silent)
        found: dict[tuple[str, str], dict[str, Any]] = {("silent", server): {"server": server} for server in out}
        found |= {
            (UNSEEN, one.name): {"seen": list(one.holders), "wanted": one.wanted, "silent": out}
            for one in kept(view)
            if one.leader and len(one.copies) < one.wanted
        }
        found |= {
            (UNSEEN, name): {"seen": [], "wanted": wanted, "silent": out}
            for name, wanted in known.items()
            if name not in view.streams
        }
        found |= {("same name in two accounts", name): {} for name in view.twice}
        found |= self.too_large(view)
        found |= {
            (RIGHTS_SHORT, one.name): {"lacks": len(lacks), "first": lacks[0]}
            for one in kept(view)
            if (lacks := self.lacks(one))
        }
        self.amiss = {key: self.amiss.get(key, now) for key in found}
        self.named &= set(found)
        for (step, name), since in self.amiss.items():
            if (step, name) not in self.named and now - since >= self.settings.leaderless_s:
                self.named.add((step, name))
                self.note("" if step == "silent" else name, step, found[(step, name)] | {"alert": True})

    def too_large(self, view: watch.View) -> dict[tuple[str, str], dict[str, Any]]:
        """The kept streams whose repair needs more memory than the keeper may hold, each with its keys, the bytes
        it needs and the room there is; a stream with a history only for a keeper that mends such streams, and none
        when nothing says how much the keeper may hold."""
        held, mends = self.settings.memory, self.settings.mends_history
        found = dict[tuple[str, str], dict[str, Any]]()
        for one in kept(view) if held else []:
            keys, wants = needs(one)
            if wants > held and (mends or not one.history):
                found[(TOO_LARGE, one.name)] = {"keys": keys, "needs": wants, "room": held}
        return found

    async def home(self, client: Client, view: watch.View) -> None:
        settings = self.settings
        for name in settings.streams:
            if name in view.streams and view.streams[name].leader not in ("", settings.lead_on):
                if await lead.hand(client, settings.monitors, name, settings.lead_on):
                    self.note(name, "lead handed", {"leader": settings.lead_on})

    async def tick(self, client: Client, now: float) -> list[Outcome]:
        """One look at the servers, the repairs that are due, the gate opened last, the record of the repair left
        beside it and the lead handed back. A keeper that only looks writes down once, with its alert, each stream it
        would repair."""
        settings = self.settings
        view = await asyncio.to_thread(watch.read, settings.monitors)
        self.look_kept()
        if not self.looked:
            self.looked = True
            leaders = {one.name: one.leader for one in kept(view)}
            history = [one.name for one in kept(view) if one.history]
            self.tell({"step": "first look", "leaders": leaders, "silent": list(view.silent), "history": history})
        await self.own(client, view, now)
        self.findings(view, now)
        down, due = self.due(view, now)
        if settings.look_only:
            for stream in due:
                why = HISTORY if stream.history and not settings.mends_history else ""
                why = why or (TOO_LARGE if self.outgrows(stream) else "")
                why = why or (RIGHTS if self.lacks(stream) else "")
                step = "would refuse" if why else "would repair"
                if self.told_once(stream.name, step):
                    seen: dict[str, Any] = {"copies": [asdict(one) for one in stream.copies], "alert": True}
                    self.note(stream.name, step, seen | ({"why": why} if why else {}))
            return []
        if down:
            self.settled_at.clear()
        outcomes = [done for stream in due if (done := await self.tried(client, stream)) is not None]
        stopped = self.halted()
        mine = [one for one in down if settings.mends_history or not one.history]
        if (outcomes or (settings.rescue / GATE).exists()) and len(outcomes) == len(mine) and not stopped:
            if await self.open(client):
                self.note(settings.gate_stream, "opened")
            else:
                self.stop(settings.gate_stream, "the gate can not be opened as it stood before the repair")
        if not down and not stopped and not (settings.rescue / GATE).exists():
            self.settled()
        if (settings.rescue / RECORD_OWED).exists() and not stopped:
            await self.leave(client)
        if settings.lead_on and not mine:
            await self.home(client, view)
        return outcomes

    def told_once(self, name: str, why: str) -> bool:
        """Whether this is new to say about the stream; the same words are not written down a second time in a row."""
        new = self.said.get(name) != why
        self.said[name] = why
        return new


async def connected(keeper: Keeper) -> Client:
    """A connection to the servers, asked for again every second until one takes it."""
    settings, failed = keeper.settings, ""
    options: dict[str, Any] = {"name": connection_name(), **settings.connect}
    while True:
        client = Client()
        try:
            await client.connect(settings.url, max_reconnect_attempts=-1, reconnect_time_wait=1, **options)
            return client
        except (NatsError, OSError) as error:
            if repr(error) != failed:
                failed = repr(error)
                keeper.note("", "no server takes the keeper's connection", {"why": failed, "alert": True})
            await asyncio.sleep(AGAIN_S)


async def run(settings: Settings, tell: Callable[[dict[str, Any]], None] = print) -> None:
    """Look for ever. A look that fails is written down once with its alert and the next one comes all the same: the
    keeper has to be there when the servers come back. The alert lines leave beside the looks, so a topic that is
    slow or away holds no look back."""
    keeper = Keeper(settings, tell)
    room = shutil.disk_usage(settings.rescue)
    said: dict[str, Any] = {"look_only": settings.look_only, "keeps": KEEPS}
    said |= {"machine": settings.machine, "rescue": str(settings.rescue)}
    said |= {"rescue_bytes": room.total, "rescue_free": room.free, "looked_before": keeper.before()}
    keeper.note("", "started", said)
    sending = asyncio.create_task(keeper.sends())
    try:
        client = await connected(keeper)
        try:
            while True:
                try:
                    await keeper.tick(client, time.monotonic())
                    keeper.failed = ""
                except Exception as error:
                    if repr(error) != keeper.failed:
                        keeper.failed = repr(error)
                        keeper.note("", "look failed", {"why": keeper.failed, "alert": True})
                if keeper.owed or keeper.left_out:
                    keeper.owes.set()
                await scheduled_wait(settings.tick_s, start_scheduler=False)
        finally:
            await client.close()
    finally:
        sending.cancel()
