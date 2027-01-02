"""The power cut of 26 December 2026, played on throwaway message servers.

`python -m tests.chaos.power --folder FOLDER` starts four servers of the pinned release with the settings of the live
ones, each under the watch of tests.chaos.disk, writes records to both record streams and to a store beside them that
holds three copies as they do, ends every server at once in the middle of the writes, takes away what each had not
synced, starts them again and reports whether each of these streams leads again and holds every acknowledged record,
and which stream with more than one copy is left without a leader. No machine is touched: a server is a process and
its disk a folder. Exit 1 when a stream does not come back; the report and every server's log stay in FOLDER.
"""

import argparse
import asyncio
import itertools
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import nats
from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.errors import Error as NatsError
from nats.js import JetStreamContext
from nats.js.api import PubAck
from nats.js.errors import NotFoundError

from scripts.events.nats import KV_HISTORY
from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.stream_keeper import files, rights
from scripts.stream_keeper import watch as pages
from tests.chaos import disk, tasks
from tests.chaos.fronts import Fronts
from tests.chaos.starters import Starters
from tests.events.nats_server import wait_listening

CLUSTER = "agentihooks-swarm-nats"
SERVERS = tuple(f"{CLUSTER}-{number}" for number in range(4))
STORE_ROOM = 8 << 30
MEMORY_GOAL = "2GiB"
BUCKETS = (BUCKET, LOGIN_BUCKET)
BESIDE = "beside-the-records"
STORES = (*BUCKETS, BESIDE)
KEYS, FILL, WRITERS, COLD, REMEMBERED = 400, 2000, 4, 300, 64
GATE = f"$KV.{BUCKET}._gate"
RECORD, RECORD_S = f"$KV.{BUCKET}._keeper", 15.0
OPEN = b"records"
KEEPER_WAITS_S, KEEPER_LOOKS_S, KEEPER_HELD_S, COPIES_S, EARLY_S = 8.0, 2.0, 10.0, 60.0, 30.0
MOST_WRITE_S, LEAST_RECORDS, COMPACTED_S = 40.0, 12_000, 20.0
OLDER_PAUSE_S = 0.004
STRANDED_KEY, STRANDED_S = "own", 3.0
READ_S, REFUSED_S = 10.0, 10.0
LIVE_WAITS_S, HOME_S = 20.0, 90.0
MOST_NAMED = 4
GONE, DELETED, ENDS = 100, "KV-Operation", "Nats-TTL"
RECORDS_ONLY = {"allow_atomic": True, "allow_direct": True, "allow_msg_ttl": True}
PORTS = itertools.count(20000 + int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:]) * 1000)
HELD: list[socket.socket] = []
AFTER = b"after the return"
WARM = 100
MANY, WAVE, ANSWERS, INBOX = 12_000, 500, "$JS.FC.>", "_INBOX.>"
EVIDENCE, MOST_KEPT = "PROOF_REPORT_DIR", 1 << 20
TOKEN = "files.token"
COPIED = tuple(("$G", f"KV_{bucket}") for bucket in STORES)
STUCK = ("catchup aborted, no leader", "Draining and replaying snapshot", "lost quorum", "No quorum")
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class Scene:
    """Where each machine's server stands and how they keep their records. `reached_s` says for each machine how old a
    write had to be for its kernel to have written it to the disk when the power went, `sync_on` gives a machine its
    own sync interval, `lead` names the server that leads both record streams, and `keeper` runs the stream keeper
    after the cut. `loss_s` is how long before the cut an acknowledged write of a key that is still being rewritten
    may be lost, None when no such write has to be held; a key written once long before the cut is always held. In a
    `served` scene the keeper reaches every store only through a file server beside its message server. With
    `starters` the swarm's own hub, hive endpoint, controller and worker run on the servers, end with them and start
    again with them, and the keeper starts `keeper_after_s` later, longer than a starter that gives up waits. The
    server `early` names ends some seconds before the others with all it wrote on its disk: its copy then stands,
    older than theirs, as one did on 26 December 2026. With `early_stuck` it is first made to lead every store, cut
    off from the rest by a relay of the play, and sent that many writes of its own keys in each store, which no other
    copy takes before it ends: its own log then holds them in every play, and it counts them once it leads again.
    When the stores lead without it the play writes those keys again, so the copies that ran on hold a newer
    acknowledged record of each, which the store beside the records is owed. `lost` names the
    machines the scene takes away, every machine when it names none. With `apart_s` they lose no power: every server
    runs on, and each route between them and the other machines passes a relay of the play that is closed and
    refuses for that long, as two hosts whose one link is down. The keeper of a scene counts a stream as without a
    leader after `keeper_waits_s`. With `login` the servers ask for a login: the play's own may do everything, the
    keeper's may publish only what the keeper's rights name for the scene's stores. With `many` the swarm's records
    hold that many more keys written once: enough of them make the servers ask a reader of the whole stream to
    answer their flow control, as they ask every reader of a live store."""

    name: str
    machines: tuple[str, ...]
    copies: tuple[int, ...]
    sync: str
    reached_s: Mapping[str, float]
    sync_takes_s: Mapping[str, float] = field(default_factory=dict)
    sync_on: Mapping[str, str] = field(default_factory=dict)
    lead: int | None = None
    keeper: bool = False
    loss_s: float | None = 0.0
    served: bool = False
    starters: bool = False
    keeper_after_s: float = 0.0
    early: int | None = None
    early_stuck: int = 0
    lost: tuple[str, ...] = ()
    apart_s: float = 0.0
    keeper_waits_s: float = KEEPER_WAITS_S
    login: bool = False
    many: int = 0


NIGHT = Scene(
    "the servers as they stood on 26 December 2026",
    ("k8s-worker-1", "k8s-worker-2", "k8s-worker-1", "worker-001"),
    (0, 1, 2),
    "",
    {"k8s-worker-2": 4.0, "worker-001": 4.0, "k8s-worker-1": 2.0},
    loss_s=None,
)
DRIVES = {"k8s-worker-1": 0.017, "k8s-worker-2": 0.034, "worker-001": 0.0012}
KEPT = Scene(
    "every write synced, the copies on three machines",
    NIGHT.machines,
    (0, 1, 3),
    "always",
    NIGHT.reached_s,
)
FAST = replace(
    KEPT,
    name="every write synced on the fast drive that leads, every second on the others, the copies on three machines",
    sync="1s",
    sync_on={"worker-001": "always"},
    lead=3,
    loss_s=1.5,
)
ONE_HOST = replace(FAST, keeper=True, loss_s=0.0, keeper_waits_s=LIVE_WAITS_S)
SCENES = {
    "night": NIGHT,
    "night-keeper": replace(NIGHT, name=f"{NIGHT.name}, with the stream keeper", keeper=True),
    "night-keeper-three": replace(
        NIGHT,
        name="three servers that hold a copy each and no spare one, with the stream keeper",
        machines=NIGHT.machines[:3],
        keeper=True,
    ),
    "night-keeper-stands": replace(
        NIGHT,
        name="an older copy that stands beside two newer ones that wait, with a spare server and the stream keeper",
        keeper=True,
        early=1,
    ),
    "night-keeper-stands-own": replace(
        NIGHT,
        name=(
            "an older copy that stands beside two newer ones that wait, with a spare server and the stream keeper, "
            "stranded first with writes that no copy but its own took, of keys the others then wrote again"
        ),
        keeper=True,
        early=1,
        early_stuck=WRITERS,
    ),
    "night-keeper-three-stands": replace(
        NIGHT,
        name="an older copy that stands beside two newer ones that wait, on three servers, with the stream keeper",
        machines=NIGHT.machines[:3],
        keeper=True,
        early=1,
    ),
    "night-keeper-served": replace(
        NIGHT, name=f"{NIGHT.name}, with the stream keeper behind file servers", keeper=True, served=True
    ),
    "night-keeper-login": replace(
        NIGHT,
        name=f"{NIGHT.name}, with the stream keeper on a login of its rights alone",
        keeper=True,
        login=True,
        many=MANY,
    ),
    "night-whole": replace(
        NIGHT,
        name=f"{NIGHT.name}, with the stream keeper and the swarm's starters",
        keeper=True,
        starters=True,
        keeper_after_s=KEEPER_HELD_S,
    ),
    "kept": KEPT,
    "second": replace(KEPT, name="synced every second, the copies on three machines", sync="1s", loss_s=None),
    "second-drives": replace(
        KEPT, name="synced every second, the copies on three machines", sync="1s", sync_takes_s=DRIVES
    ),
    "fast": FAST,
    "fast-worker-lost": replace(ONE_HOST, name=f"{FAST.name}, worker 001 alone loses power", lost=("worker-001",)),
    "fast-anton-lost": replace(
        ONE_HOST, name=f"{FAST.name}, Anton alone loses power", lost=("k8s-worker-1", "k8s-worker-2")
    ),
    "fast-apart": replace(
        ONE_HOST,
        name=f"{FAST.name}, Anton and worker 001 do not reach each other for five seconds",
        lost=("worker-001",),
        apart_s=5.0,
    ),
    "fast-drives": replace(FAST, sync_takes_s=DRIVES),
    "night-drives": replace(NIGHT, sync_takes_s=DRIVES),
    "kept-drives": replace(KEPT, sync_takes_s=DRIVES),
}


def stream(bucket: str) -> str:
    return f"KV_{bucket}"


def own_port() -> int:
    """A port below those the kernel lends to outgoing connections, so no connection takes it while its server is
    down between the cut and the start; every worker of a test run counts in a thousand of its own, so two plays
    side by side never give two servers the same port. The port stays bound until this process ends;
    its server may share it only from after the bind on, so the bind itself finds a port that is free."""
    for port in PORTS:
        hold = socket.socket()
        try:
            hold.bind(("127.0.0.1", port))
        except OSError:
            hold.close()
            continue
        hold.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        HELD.append(hold)
        return port
    raise RuntimeError("no port is free")


class Server:
    """One message server: a process under the disk watch, with a folder as its disk."""

    def __init__(self, folder: Path, name: str, machine: str, binary: str) -> None:
        self.folder, self.name, self.machine, self.binary = folder, name, machine, binary
        self.sync_takes_s = 0.0
        self.client, self.route, self.monitor, self.files = own_port(), own_port(), own_port(), own_port()
        self.data, self.journal, self.log = folder / "data", folder / "journal", folder / "server.log"
        self.before = folder / "before"
        self.front, self.nowhere = 0, 0
        self.users = list[dict[str, Any]]()
        self.process: subprocess.Popen[bytes] | None = None

    def settings(self, routes: list[str], sync: str) -> dict[str, Any]:
        """What the chart gives a live server, without its logins and certificates. A server with a front tells the
        others a port where nothing listens as its own address, so none dials a way to it that its settings do not
        name: every route is one of the settings, direct on its own side and through a front to the other side."""
        kept = {"store_dir": str(self.data), "max_file_store": STORE_ROOM} | ({"sync_interval": sync} if sync else {})
        told = {"advertise": f"127.0.0.1:{self.nowhere}"} if self.front else {}
        return {
            "server_name": self.name,
            "listen": f"127.0.0.1:{self.client}",
            "http": f"127.0.0.1:{self.monitor}",
            "server_tags": [self.name],
            "max_control_line": 65536,
            "jetstream": kept,
            "cluster": {"name": CLUSTER, "listen": f"127.0.0.1:{self.route}", "routes": routes} | told,
        } | ({"authorization": {"users": self.users}} if self.users else {})

    def start(self) -> None:
        """Start the server under the disk watch, after the copy of its record streams that the step before a
        live server's start takes."""
        with suppress(files.NoCopy):
            files.keep(self.data, self.before, COPIED, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        watch = [sys.executable, "-m", "tests.chaos.disk", str(self.journal)]
        with self.log.open("a") as out:
            self.process = subprocess.Popen(
                [*watch, self.binary, "-c", str(self.folder / "server.conf")],
                stdout=out,
                stderr=subprocess.STDOUT,
                env={**os.environ, "GOMEMLIMIT": MEMORY_GOAL, disk.SYNC_TAKES: str(self.sync_takes_s)},
            )
        wait_listening(self.client, self.process, 30, self.log)

    def pid(self) -> int:
        return disk.synced(self.journal)[0]

    def end(self) -> None:
        """End the server as a power cut does, without a word to it."""
        if self.process is not None and self.process.poll() is None:
            with suppress(ProcessLookupError):
                os.kill(self.pid(), signal.SIGKILL)
            self.process.wait(30)

    def snapshots(self) -> dict[str, set[str]]:
        """The snapshot each stream's raft group holds, by the group's folder."""
        groups = (self.data / "jetstream" / "$SYS" / "_js_").glob("S-*")
        return {group.name: {one.name for one in (group / "snapshots").glob("snap.*")} for group in groups}

    def compacted(self, before: dict[str, set[str]]) -> bool:
        """Whether every stream's group has written a snapshot that `before` does not hold."""
        now = self.snapshots()
        return bool(before) and all(now.get(group, set()) - held for group, held in before.items())

    def holds(self) -> dict[str, Any]:
        """What this server says it holds of every stream, read from its monitor; the error's name when it is silent."""
        try:
            with DIRECT.open(f"http://127.0.0.1:{self.monitor}/jsz?accounts=true&streams=true", timeout=3) as page:
                found = json.load(page)
        except (OSError, ValueError) as error:
            return {"silent": type(error).__name__}
        said = {"meta_leader": (found.get("meta_cluster") or {}).get("leader", "")}
        for account in found.get("account_details") or []:
            for held in account.get("stream_detail") or []:
                group = held.get("cluster") or {}
                said[held["name"]] = {"last_seq": held["state"]["last_seq"], "leader": group.get("leader", "")}
        return said

    def stuck(self, since: int) -> dict[str, int]:
        """How often the log, from byte `since` on, says the server waits for a leader or has no majority."""
        with self.log.open("rb") as log:
            log.seek(since)
            text = log.read().decode(errors="replace")
        return {words: text.count(words) for words in STUCK if words in text}


class Cluster:
    def __init__(self, folder: Path, scene: Scene, binary: str) -> None:
        self.scene = scene
        self.servers = [
            Server(folder / name, name, machine, binary)
            for name, machine in zip(SERVERS[: len(scene.machines)], scene.machines, strict=True)
        ]
        self.fronts: Fronts | None = None
        self.reached_apart, self.routes_cut = dict[str, list[str]](), 0
        if scene.apart_s or scene.early_stuck:
            for one in self.servers:
                one.front, one.nowhere = own_port(), own_port()
            self.fronts = Fronts({one.front: one.route for one in self.servers})
        self.logins = {user: secrets.token_hex(16) for user in ("play", "keeper")} if scene.login else {}
        for one in self.servers:
            one.users = self.users()
            one.sync_takes_s = scene.sync_takes_s.get(one.machine, 0.0)
            one.folder.mkdir(parents=True)
            sync = scene.sync_on.get(one.machine, scene.sync)
            (one.folder / "server.conf").write_text(json.dumps(one.settings(self.routes(one), sync)))

    def routes(self, of: Server) -> list[str]:
        lost = self.scene.lost
        cut_off = self.servers[self.scene.early] if self.scene.early_stuck and self.scene.early is not None else None

        def apart(one: Server) -> bool:
            return one.machine in lost or one is cut_off

        far = {one.name for one in self.servers if one.front and apart(one) != apart(of)}
        return [f"nats://127.0.0.1:{one.front if one.name in far else one.route}" for one in self.servers]

    def reached(self) -> dict[str, list[str]]:
        found = dict[str, list[str]]()
        for one in self.servers:
            with DIRECT.open(f"http://127.0.0.1:{one.monitor}/routez", timeout=3) as page:
                found[one.name] = sorted({route["remote_name"] for route in json.load(page)["routes"]})
        return found

    def kept_apart(self) -> dict[str, Any]:
        if self.fronts is None:
            return {}
        relays = {"routes_cut": self.routes_cut, "relay_errors": list(self.fronts.errors)}
        return {"reached_while_apart": self.reached_apart} | relays

    def users(self) -> list[dict[str, Any]]:
        if not self.logins:
            return []
        stores = {stream(bucket): [f"$KV.{bucket}.>"] for bucket in STORES}
        may = {"publish": {"allow": rights.publishes(stores)}, "subscribe": {"allow": [INBOX]}}
        keeper = {"user": "keeper", "password": self.logins["keeper"], "permissions": may}
        return [{"user": "play", "password": self.logins["play"]}, keeper]

    def url(self, one: Server, user: str = "play") -> str:
        login = f"{user}:{self.logins[user]}@" if self.logins else ""
        return f"nats://{login}127.0.0.1:{one.client}"

    async def login_held(self, client: Client) -> dict[str, Any]:
        if not self.logins:
            return {}
        beyond = f"$JS.API.STREAM.DELETE.{stream(BUCKET)}"
        held = await refused(self.url(self.servers[0], "keeper"), beyond)
        return {"keeper_login_refused": held, "flow_control_answered": await answered(client)}

    @property
    def urls(self) -> list[str]:
        return [self.url(one) for one in self.servers]

    @property
    def taken(self) -> list[Server]:
        """The servers of the machines the scene takes away, every server when it names none."""
        return [one for one in self.servers if not self.scene.lost or one.machine in self.scene.lost]

    def start(self) -> None:
        """Start every server that does not run."""
        if self.fronts is not None and not self.fronts.thread.is_alive():
            self.fronts.start()
        for one in self.servers:
            if one.process is None or one.process.poll() is not None:
                one.start()

    def end(self) -> None:
        for one in self.servers:
            one.end()
        if self.fronts is not None:
            self.fronts.end()

    def settle(self, machine: str) -> None:
        for one in self.servers:
            if one.machine == machine:
                disk.settle(one.data, one.journal)

    def end_early(self) -> bool:
        if self.scene.early is None:
            return False
        early = self.servers[self.scene.early]
        disk.settle(early.data, early.journal)
        early.end()
        return True

    @asynccontextmanager
    async def stranded(self, client: Client) -> AsyncGenerator[None]:
        """In a scene with `early_stuck`: give the early server the lead of every store, cut it off from the rest by
        its relay and send it writes that no other copy takes; the relay opens again when the block is left, and
        the caller ends the server inside it."""
        if not self.scene.early_stuck or self.scene.early is None or self.fronts is None:
            yield
            return
        early = self.servers[self.scene.early]
        for bucket in STORES:
            await hand(client, stream(bucket), early.name)
        self.fronts.close()
        try:
            await stuck_writes(self, early, self.scene.early_stuck)
            yield
        finally:
            self.fronts.open()

    def cut(self) -> dict[str, dict[str, int]]:
        """End every server the scene takes away at once and take away what each had not synced; the bytes each
        file of each server lost, none for a server that kept its power."""
        taken = self.taken
        for pid in [one.pid() for one in taken if one.process is not None and one.process.poll() is None]:
            os.kill(pid, signal.SIGKILL)
        for one in taken:
            one.end()
        return {one.name: disk.cut(one.data, one.journal) if one in taken else {} for one in self.servers}

    async def away(self) -> dict[str, dict[str, int]]:
        """Take the scene's machines away: cut from power, or with `apart_s` out of the others' reach for that long
        while every server runs, with nothing of their disks lost; the bytes each file of each server lost."""
        if (self.scene.lost and not self.taken) or (self.scene.apart_s and not self.scene.lost):
            raise ValueError(f"the scene takes none of its machines away: {self.scene.lost}")
        if self.fronts is None or not self.scene.apart_s:
            return self.cut()
        self.routes_cut = self.fronts.close()
        await asyncio.sleep(self.scene.apart_s / 2)
        self.reached_apart = await asyncio.to_thread(self.reached)
        await asyncio.sleep(self.scene.apart_s / 2)
        self.fronts.open()
        return {one.name: {} for one in self.servers}


@dataclass
class Written:
    """What the servers acknowledged: how many writes, and for every key the numbers of its last acknowledged writes
    with their times. `sure` names keys whose last acknowledged write is owed whatever `loss_s` says."""

    acked: dict[str, list[tuple[float, int]]] = field(default_factory=dict)
    writes: int = 0
    refused: int = 0
    pause_s: float = 0.0
    sure: set[str] = field(default_factory=set)

    def note(self, key: str, count: int) -> None:
        self.acked[key] = [*self.acked.get(key, [])[-REMEMBERED:], (time.monotonic(), count)]
        self.writes += 1

    def owed(self, cut_at: float, loss_s: float | None) -> dict[str, int]:
        """The write of every key the stream must still hold after a cut at `cut_at`."""
        found = dict[str, int]()
        for key, writes in self.acked.items():
            held = key.startswith("cold.") or key in self.sure
            safe = [count for at, count in writes if held or (loss_s is not None and at <= cut_at - loss_s)]
            if safe:
                found[key] = safe[-1]
        return found


async def unheard(_: Exception) -> None:
    """A connection that breaks at the cut is part of the play."""


async def connect(urls: list[str]) -> Client:
    stop, last = time.monotonic() + 30, None
    while time.monotonic() < stop:
        try:
            return await nats.connect(
                urls, connect_timeout=2, max_reconnect_attempts=-1, reconnect_time_wait=0.2, error_cb=unheard
            )
        except (OSError, NatsError) as error:
            last = error
            await asyncio.sleep(0.2)
    raise RuntimeError(f"no server took a connection: {last!r}")


async def refused(url: str, subject: str) -> bool:
    """Whether the servers refuse the login a publish to the subject. They say so on the connection some time
    after the publish, so their word is waited for, at most `REFUSED_S`."""
    violation = asyncio.Event()

    async def heard(error: Exception) -> None:
        if "permissions violation" in str(error).lower():
            violation.set()

    client = await nats.connect(url, connect_timeout=2, error_cb=heard)
    try:
        await client.publish(subject, b"{}")
        await client.flush(2)
        with suppress(TimeoutError):
            await asyncio.wait_for(violation.wait(), REFUSED_S)
    finally:
        await client.close()
    return violation.is_set()


async def answered(client: Client) -> dict[str, int]:
    """How often a reader answered the servers' flow control from now on, by stream; the counts grow while the play
    goes on."""
    found = dict[str, int]()

    async def one(answer: Msg) -> None:
        name = answer.subject.split(".")[2]
        found[name] = found.get(name, 0) + 1

    await client.subscribe(ANSWERS, cb=one)
    return found


async def ask(client: Client, subject: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """One answer of the JetStream API; a silent server answers with the error's name as its description."""
    try:
        answer = await client.request(f"$JS.API.{subject}", json.dumps(body or {}).encode(), timeout=2)
    except (NatsError, OSError) as error:
        return {"error": {"description": type(error).__name__}}
    return json.loads(answer.data)


def made(bucket: str, copies: int) -> dict[str, Any]:
    """The settings of a store's stream: a record stream as the swarm makes it, one record a key that may carry a
    lifetime, and the store beside them as the swarm makes its own stores, which keep a history and give no record a
    lifetime."""
    kept = bucket == BESIDE
    return {
        "name": stream(bucket),
        "subjects": [f"$KV.{bucket}.>"],
        "max_msgs_per_subject": KV_HISTORY if kept else 1,
        "discard": "new",
        "deny_delete": True,
        "storage": "file",
        "num_replicas": copies,
    } | ({} if kept else RECORDS_ONLY)


def erased(bucket: str) -> dict[str, str]:
    """The headers of the record that deletes a key: in a record stream it ends by itself after a second and leaves
    nothing of the key, in a store that keeps a history it stays as the newest record of the key."""
    return {DELETED: "DEL"} | ({} if bucket == BESIDE else {ENDS: "1s"})


async def provision(client: Client, scene: Scene) -> dict[str, Written]:
    """Both record streams and the store beside them that no settings of the keeper name, each made by `made`, three
    copies on the scene's servers, then free of a placement as the live ones are; the gate that says the records are
    open; and in each stream the keys that are written once."""
    away = [f"!{name}" for number, name in enumerate(SERVERS) if number not in scene.copies]
    written = {bucket: Written() for bucket in STORES}
    for bucket in STORES:
        config = made(bucket, len(scene.copies))
        stop = time.monotonic() + 30
        while "error" in (
            made_now := await ask(client, f"STREAM.CREATE.{stream(bucket)}", config | {"placement": {"tags": away}})
        ):
            if time.monotonic() > stop:
                raise RuntimeError(f"{stream(bucket)} was not made: {made_now['error']}")
            await asyncio.sleep(0.3)
        await led(client, stream(bucket), 30, whole=True)
        await ask(client, f"STREAM.UPDATE.{stream(bucket)}", config)
        if scene.lead is not None:
            await hand(client, stream(bucket), SERVERS[scene.lead])
        for number in range(COLD):
            await client.request(f"$KV.{bucket}.cold.{number}", b"1:".ljust(FILL, b"."), timeout=5)
            written[bucket].note(f"cold.{number}", 1)
        for number in range(WARM):
            await client.request(f"$KV.{bucket}.warm.{number}", b"1:".ljust(FILL, b"."), timeout=5)
        for number in range(GONE):
            await client.request(f"$KV.{bucket}.gone.{number}", b"1:".ljust(FILL, b"."), timeout=5)
            await client.request(f"$KV.{bucket}.gone.{number}", b"", timeout=5, headers=erased(bucket))
    await once_more(client, scene.many, written[BUCKET])
    await client.request(GATE, OPEN, timeout=5)
    return written


async def once_more(client: Client, many: int, written: Written) -> None:
    """Write `many` more keys of the swarm's records once, a wave of them at a time; each is owed as a cold key is."""
    for first in range(COLD, COLD + many, WAVE):
        keys = [f"cold.{number}" for number in range(first, min(first + WAVE, COLD + many))]
        await asyncio.gather(*(client.request(f"$KV.{BUCKET}.{key}", b"1:", timeout=5) for key in keys))
        for key in keys:
            written.note(key, 1)


async def stuck_writes(cluster: Cluster, early: Server, count: int) -> None:
    """Send the early server, cut off and still leading every store, `count` writes of its own keys in each store.
    No other copy takes one before it ends, so none is counted or acknowledged and its own log holds them all; a
    write that is acknowledged says the server was not cut off."""
    client = await nats.connect(cluster.url(early), connect_timeout=2, error_cb=unheard)
    try:
        js = client.jetstream()
        sent = [
            js.publish(f"$KV.{bucket}.{STRANDED_KEY}.{number}", b"1:".ljust(FILL, b"."), timeout=STRANDED_S)
            for bucket in STORES
            for number in range(count)
        ]
        if any(isinstance(one, PubAck) for one in await asyncio.gather(*sent, return_exceptions=True)):
            raise RuntimeError(f"{early.name} had a write acknowledged while it was cut off")
    finally:
        await client.close()


async def overtake(js: JetStreamContext, count: int, written: dict[str, Written]) -> None:
    """Write every stranded key once more, acknowledged by the copies that run on: a newer record of the key than
    the one the early server's own log holds. The store beside the records keeps every record it took, so both
    of its other copies hold this one at the cut and it is owed there; a record stream may lose it with its last
    seconds, as it may lose any write of them."""
    for bucket in STORES:
        for number in range(count):
            stop = time.monotonic() + EARLY_S
            while True:
                try:
                    await js.publish(f"$KV.{bucket}.{STRANDED_KEY}.{number}", b"2:".ljust(FILL, b"."), timeout=5)
                    break
                except (NatsError, OSError):
                    if time.monotonic() > stop:
                        raise
                    await asyncio.sleep(0.25)
            written[bucket].note(f"{STRANDED_KEY}.{number}", 2)
    written[BESIDE].sure |= {f"{STRANDED_KEY}.{number}" for number in range(count)}


async def hand(client: Client, name: str, server: str) -> None:
    """Give the lead of the stream to the server, asking again until it holds it."""
    stop = time.monotonic() + 30
    while await led(client, name, 5, whole=True) != server:
        if time.monotonic() > stop:
            raise RuntimeError(f"{server} does not lead {name}")
        await ask(client, f"STREAM.LEADER.STEPDOWN.{name}", {"placement": {"preferred": server}})
        await asyncio.sleep(0.5)


async def led(client: Client, name: str, within_s: float, whole: bool = False) -> str:
    """The server that leads the stream, with every copy current when `whole` is asked; an empty text when none does
    in time."""
    stop = time.monotonic() + within_s
    while True:
        group = (await ask(client, f"STREAM.INFO.{name}")).get("cluster") or {}
        late = [one for one in group.get("replicas") or [] if not one.get("current") or one.get("offline")]
        if group.get("leader") and not (whole and late):
            return group["leader"]
        if time.monotonic() > stop:
            return ""
        await asyncio.sleep(0.25)


async def write(js: JetStreamContext, bucket: str, number: int, written: Written) -> None:
    """Write the writer's keys over and over, with the store's pause after each write once it was given one."""
    count = 0
    while True:
        key = f"{number}.{count % KEYS}"
        count += 1
        try:
            await js.publish(f"$KV.{bucket}.{key}", f"{count}:".encode().ljust(FILL, b"."), timeout=5)
        except (NatsError, OSError):
            written.refused += 1
            await asyncio.sleep(0.05)
        else:
            written.note(key, count)
            if written.pause_s:
                await asyncio.sleep(written.pause_s)


async def last_of(js: JetStreamContext, bucket: str, key: str) -> Any:
    """The last record of the key, asked again for `READ_S` while the stream refuses: a lead that is handed over
    and copies that choose their leader anew refuse a read for a moment. A key the stream does not hold is told at
    once."""
    stop = time.monotonic() + READ_S
    while True:
        try:
            return await js.get_last_msg(stream(bucket), f"$KV.{bucket}.{key}")
        except NotFoundError:
            raise
        except (NatsError, OSError):
            if time.monotonic() > stop:
                raise
            await asyncio.sleep(0.25)


async def last_seconds(js: JetStreamContext, cluster: Cluster) -> None:
    """Write down each machine's disk at the age its kernel had reached, the oldest first, write the warm keys once
    more, which no disk holds at the cut, then wait until every copy has compacted its log once more: its snapshot
    is synced and so ahead of the records on its disk at the cut, and names the warm keys' first records deleted."""
    ages = sorted(cluster.scene.reached_s.items(), key=lambda item: -item[1])
    for (machine, age), following in zip(ages, [*ages[1:], ("", 0.0)], strict=True):
        cluster.settle(machine)
        await asyncio.sleep(age - following[1])
    for bucket in STORES:
        for number in range(WARM):
            await js.publish(f"$KV.{bucket}.warm.{number}", b"2:".ljust(FILL, b"."), timeout=5)
    holders = [cluster.servers[number] for number in cluster.scene.copies if number != cluster.scene.early]
    before, stop = [one.snapshots() for one in holders], time.monotonic() + COMPACTED_S
    while time.monotonic() < stop and not all(one.compacted(old) for one, old in zip(holders, before, strict=True)):
        await asyncio.sleep(0.05)


async def fill(client: Client, cluster: Cluster, written: dict[str, Written]) -> None:
    """Wait until every store holds enough for every copy to have compacted its log, then through the last seconds
    before the cut. A scene's early server ends before them, and they begin once every stream leads without it and
    the keys it was stranded with are written again."""
    began = time.monotonic()
    while time.monotonic() - began < MOST_WRITE_S and min(one.writes for one in written.values()) < LEAST_RECORDS:
        await asyncio.sleep(0.5)
    async with cluster.stranded(client):
        ended = cluster.end_early()
    if ended:
        written[BESIDE].pause_s = OLDER_PAUSE_S
        for bucket in STORES:
            if not await led(client, stream(bucket), EARLY_S):
                raise RuntimeError(f"{stream(bucket)} has no leader {EARLY_S:g} s after the early server ended")
        await overtake(client.jetstream(), cluster.scene.early_stuck, written)
    await last_seconds(client.jetstream(), cluster)


async def missing(client: Client, bucket: str, owed: Mapping[str, int]) -> list[str]:
    """The keys whose owed write the stream no longer holds; a stream that gives no answer is not asked for the
    rest."""
    js, lost = client.jetstream(timeout=5), []
    for key, count in sorted(owed.items()):
        try:
            held = await last_of(js, bucket, key)
        except NotFoundError:
            lost.append(f"{key}: NotFoundError")
            continue
        except (NatsError, OSError) as error:
            lost.append(f"{key}: {type(error).__name__}, the rest was not read")
            break
        kept = int((held.data or b"0:").split(b":")[0])
        if kept < count:
            lost.append(f"{key}: holds write {kept}, write {count} was acknowledged")
    return lost


async def gate(client: Client) -> str:
    """What the gate says, an empty text when it can not be read."""
    try:
        held = await client.jetstream(timeout=5).get_last_msg(stream(BUCKET), GATE)
    except (NatsError, OSError):
        return ""
    return (held.data or b"").decode()


async def record(client: Client, folder: Path, within_s: float = RECORD_S) -> list[dict[str, Any]]:
    """The lines the keeper left beside the gate, read until they end with the last opening its journal tells or the
    time is over; none when its journal shows no repair."""
    js, began, found = client.jetstream(timeout=5), time.monotonic(), list[dict[str, Any]]()
    while any(line["step"] == "seen" for line in journal(folder)):
        told = [line["at"] for line in journal(folder) if line["step"] == "opened"][-1:]
        with suppress(NatsError, OSError, ValueError):
            found = json.loads((await js.get_last_msg(stream(BUCKET), RECORD)).data or b"[]")
        left = [line.get("at") for line in found if line.get("step") == "opened"][-1:]
        if (told and left == told) or time.monotonic() - began >= within_s:
            break
        await asyncio.sleep(0.25)
    return found


async def home(client: Client, scene: Scene, within_s: float = HOME_S) -> dict[str, str]:
    """The leader of each record stream once the scene's leading server leads both again, or as they stand when the
    time is over; nothing for a scene that takes every machine away or names no leading server."""
    if not scene.lost or scene.lead is None:
        return {}
    stop = time.monotonic() + within_s
    while True:
        found = {stream(bucket): await led(client, stream(bucket), 0.0) for bucket in BUCKETS}
        if set(found.values()) == {SERVERS[scene.lead]} or time.monotonic() > stop:
            return found
        await asyncio.sleep(0.5)


async def revived(client: Client, bucket: str) -> list[str]:
    """The keys deleted long before the cut that hold a value again; a stream that gives no answer is not asked for
    the rest."""
    js, back = client.jetstream(timeout=5), list[str]()
    for number in range(GONE):
        try:
            held = await last_of(js, bucket, f"gone.{number}")
        except NotFoundError:
            continue
        except (NatsError, OSError) as error:
            back.append(f"gone.{number}: {type(error).__name__}, the rest was not read")
            break
        if DELETED not in (held.headers or {}):
            back.append(f"gone.{number}")
    return back


async def takes(client: Client, bucket: str) -> bool:
    """Whether the stream takes one record now and hands the same one back."""
    js = client.jetstream(timeout=5)
    try:
        sent = await js.publish(f"$KV.{bucket}.after", AFTER, timeout=5)
        held = await js.get_last_msg(stream(bucket), f"$KV.{bucket}.after")
    except (NatsError, OSError):
        return False
    return held.seq == sent.seq and held.data == AFTER


async def answers(client: Client, bucket: str, within_s: float) -> None:
    """Wait until the stream takes a record again, at most `within_s`. After one host came back the copies of a
    stream choose their leader anew: the stream still names the leader it had and refuses every ask meanwhile."""
    stop = time.monotonic() + within_s
    while not await takes(client, bucket) and time.monotonic() < stop:
        await asyncio.sleep(0.25)


async def came_back(
    client: Client, owed: Mapping[str, Mapping[str, Mapping[str, int]]], within_s: float, scene: Scene
) -> dict[str, Any]:
    """Whether each record stream leads again within the time with the gate open, after how many seconds it led and
    the gate was open, which of its owed records it does not hold, by the name of each list of them, which deleted
    keys it holds again and whether it takes a record; for the store that keeps a history, how many messages and
    subjects the live stream holds once it leads. A scene that takes one host away is read once each stream takes a
    record again and its leading server leads the record streams again: copies that choose their leader anew and
    the handing over of a lead refuse a read for a moment."""
    began, found = time.monotonic(), dict[str, Any]()
    for bucket in STORES:
        if scene.lost:
            await answers(client, bucket, max(0.0, within_s - (time.monotonic() - began)))
        leader = await led(client, stream(bucket), max(0.0, within_s - (time.monotonic() - began)))
        found[stream(bucket)] = {"leader": leader, "led_after_s": since(began)}
    while (said := await gate(client)).split()[:1] != [OPEN.decode()] and time.monotonic() - began < within_s:
        await asyncio.sleep(0.25)
    opened, homes = since(began), await home(client, scene)
    for bucket in STORES:
        one = found[stream(bucket)]
        one["after_s"] = opened
        if one["leader"]:
            for kind, wanted in owed[bucket].items():
                one[kind] = await missing(client, bucket, wanted)
            one["revived"] = await revived(client, bucket)
            one["takes"] = await takes(client, bucket)
            if bucket == BESIDE:
                state = (await ask(client, f"STREAM.INFO.{stream(bucket)}"))["state"]
                one["live_messages"] = state["messages"]
                one["live_subjects"] = state.get("num_subjects", 0)
    found |= {"gate": said, "home": homes}
    return found


def way(name: str, leader: str, lines: list[dict[str, Any]]) -> str:
    """By which way the stream came back, read from the keeper's journal."""
    took = [line for line in lines if line["stream"] == name and line["step"] == "led" and line["taken_out"]]
    if not leader:
        return "not back"
    if not took:
        return "by itself"
    return "by the keeper, its records kept" if took[-1]["kept"] else "by the keeper, made anew"


def history_counts(name: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
    """How many messages and subjects the newest secured copy held, read from the keeper's journal lines for the
    stream's `read` and `mended` steps; empty when the keeper never read it."""
    read = next((line for line in lines if line["stream"] == name and line["step"] == "read"), None)
    mended = next((line for line in lines if line["stream"] == name and line["step"] == "mended"), None)
    if read is None or mended is None:
        return {}
    newest = next((note.split()[-1] for note in mended.get("notes", []) if note.startswith("newest copy")), "")
    copy = read.get("copies", {}).get(newest, {})
    return {"newest_copy": newest, "copy_messages": copy.get("messages", 0), "copy_subjects": copy.get("subjects", 0)}


def keeper(cluster: Cluster, folder: Path) -> subprocess.Popen[bytes]:
    """Start the stream keeper on the played servers, each server's folder as its store, or in a served scene the
    file server beside it, which is then its only way to the store and to the copies from before a start."""
    served = cluster.scene.served
    settings = {
        "url": cluster.url(cluster.servers[-1], "keeper"),
        "monitors": {one.name: f"http://127.0.0.1:{one.monitor}" for one in cluster.servers},
        "stores": {one.name: f"http://127.0.0.1:{one.files}" if served else str(one.data) for one in cluster.servers},
        "befores": {} if served else {one.name: str(one.before) for one in cluster.servers},
        "token_file": str(folder / TOKEN) if served else "",
        "streams": [stream(bucket) for bucket in BUCKETS],
        "rescue": str(folder / "rescue"),
        "binary": cluster.servers[0].binary,
        "leaderless_s": cluster.scene.keeper_waits_s,
        "tick_s": KEEPER_LOOKS_S,
        "lead_on": SERVERS[cluster.scene.lead] if cluster.scene.lead is not None else "",
        "mends_history": True,
    }
    (folder / "keeper.json").write_text(json.dumps(settings))
    with (folder / "keeper.log").open("w") as out:
        return subprocess.Popen(
            [sys.executable, "-m", "scripts.stream_keeper", str(folder / "keeper.json")],
            stdout=out,
            stderr=subprocess.STDOUT,
        )


def file_servers(cluster: Cluster, folder: Path) -> list[subprocess.Popen[bytes]]:
    """Start a file server beside every message server, on its store and its copies from before a start, and wait
    until each listens."""
    token = folder / TOKEN
    token.touch(mode=0o600)
    token.write_text(secrets.token_urlsafe(24))
    found = list[subprocess.Popen[bytes]]()
    for one in cluster.servers:
        argv = [sys.executable, "-m", "scripts.stream_keeper.files", str(one.data), f"127.0.0.1:{one.files}"]
        with (one.folder / "files.log").open("a") as out:
            found.append(subprocess.Popen([*argv, str(token), str(one.before)], stdout=out, stderr=subprocess.STDOUT))
    for one, process in zip(cluster.servers, found, strict=True):
        wait_listening(one.files, process, 30)
    return found


def journal(folder: Path) -> list[dict[str, Any]]:
    """The lines of the keeper's journal without the copies a `seen` line lists, which are long; a line that was cut
    off is left out. A `read` line's copies stay: each is only the small count of messages, first, last and
    subjects."""
    found, lines = folder / "rescue" / "journal.jsonl", list[dict[str, Any]]()
    for line in found.read_text().splitlines() if found.exists() else []:
        try:
            said: dict[str, Any] = json.loads(line)
        except ValueError:
            continue
        kept = said if said.get("step") == "read" else {key: value for key, value in said.items() if key != "copies"}
        lines.append(kept)
    return lines


async def paced(js: JetStreamContext, rate: float, seconds: float) -> dict[str, Any]:
    """Offer `rate` writes a second to the record stream for the time, each on its own, and say how long the
    acknowledgements took."""
    took, refused, began = list[float](), 0, time.monotonic()

    async def one(number: int) -> None:
        nonlocal refused
        sent = time.monotonic()
        try:
            await js.publish(f"$KV.{BUCKET}.paced.{number % KEYS}", b"paced".ljust(FILL, b"."), timeout=30)
        except (NatsError, OSError):
            refused += 1
        else:
            took.append(time.monotonic() - sent)

    offered = [
        asyncio.create_task(one(number))
        for number in range(int(rate * seconds))
        if not await pause(began, number, rate)
    ]
    await asyncio.gather(*offered)
    took.sort()
    at = (
        {f"p{part}": round(took[min(len(took) - 1, len(took) * part // 100)] * 1000, 1) for part in (50, 95, 99)}
        if took
        else {}
    )
    return {
        "offered_a_second": rate,
        "acknowledged_a_second": round(len(took) / (time.monotonic() - began), 1),
        "refused": refused,
        "ms": at | ({"most": round(took[-1] * 1000, 1)} if took else {}),
    }


async def pause(began: float, number: int, rate: float) -> bool:
    """Sleep until write `number` is due; never true, so a comprehension can wait in its condition."""
    await asyncio.sleep(max(0.0, began + number / rate - time.monotonic()))
    return False


async def cost(
    folder: Path, scene: Scene, rates: tuple[float, ...], seconds: float, binary: str | None = None
) -> dict[str, Any]:
    """What a write costs on the scene's servers at each offered rate; no cut is played."""
    found = shutil.which("nats-server") if binary is None else binary
    if found is None:
        raise RuntimeError("nats-server is not on PATH")
    cluster = Cluster(folder, scene, found)
    cluster.start()
    try:
        client = await connect(cluster.urls)
        await provision(client, scene)
        js = client.jetstream()
        report = {
            "scene": scene.name,
            "sync": scene.sync or "the server's default",
            "a_sync_takes_s": dict(scene.sync_takes_s),
        }
        report["rates"] = [await paced(js, rate, seconds) for rate in rates]
        await client.close()
    finally:
        cluster.end()
    (folder / "cost.json").write_text(json.dumps(report, indent=2))
    return report


def told_way(name: str, one: dict[str, Any], lines: list[dict[str, Any]]) -> None:
    """Set how the stream came back, and for one that keeps a history, how many messages and subjects the newest
    secured copy and the live stream now hold."""
    one["way"] = way(name, one["leader"], lines)
    if "live_messages" in one:
        one["history"] = {
            "live_messages": one.pop("live_messages"),
            "live_subjects": one.pop("live_subjects"),
            **history_counts(name, lines),
        }


async def play(folder: Path, scene: Scene, within_s: float, binary: str | None = None) -> dict[str, Any]:
    """One power cut on one scene; the report says for every record stream whether it came back, and after how many
    seconds the play had reached each of its stages. However the play ends, the report is written and kept."""
    found = shutil.which("nats-server") if binary is None else binary
    if found is None:
        raise RuntimeError("nats-server is not on PATH")
    cluster = Cluster(folder, scene, found)
    began, stages = time.monotonic(), dict[str, float]()
    report: dict[str, Any] = {
        "scene": scene.name,
        "sync": scene.sync or "the server's default",
        "back": False,
        "stages": stages,
    }
    writers, keeping, serving = list[asyncio.Task[None]](), None, list[subprocess.Popen[bytes]]()
    starting = Starters(folder / "starters", cluster.urls[0], own_port()) if scene.starters else None
    report["resources"] = {
        "folder": str(folder),
        "servers": {
            one.name: {"folder": str(one.folder)}
            | {key: getattr(one, key) for key in ("client", "route", "monitor", "files", "front", "nowhere")}
            for one in cluster.servers
        },
        "starters": {"folder": str(starting.folder), "port": starting.port} if starting is not None else None,
    }
    try:
        cluster.start()
        client = await connect(cluster.urls)
        written = await provision(client, scene)
        stages["streams made"] = since(began)
        report |= await cluster.login_held(client)
        if starting is not None:
            await starting.work()
            stages["starters at work"] = since(began)
        js = client.jetstream()
        writers += [
            asyncio.create_task(write(js, bucket, number, written[bucket]))
            for bucket in STORES
            for number in range(WRITERS)
        ]
        await fill(client, cluster, written)
        stages["written"] = since(began)
        before = {stream(bucket): await led(client, stream(bucket), 0.0) for bucket in STORES}
        marks = {one.name: one.log.stat().st_size for one in cluster.servers}
        copies = await asyncio.to_thread(copies_set, cluster)
        if starting is not None:
            starting.cut()
        cut_at, cut_at_ms, lost = time.monotonic(), tasks.now_ms(), await cluster.away()
        for writer in writers:
            writer.cancel()
        stages["cut"] = since(began)
        report |= cluster.kept_apart()
        cluster.start()
        stages["started again"] = since(began)
        if starting is not None:
            starting.start()
        serving += file_servers(cluster, folder) if scene.served else []
        await asyncio.sleep(scene.keeper_after_s)
        keeping = keeper(cluster, folder) if scene.keeper else None
        owed = {
            bucket: {"lost": one.owed(cut_at, scene.loss_s), "unheld": {f"warm.{number}": 1 for number in range(WARM)}}
            for bucket, one in written.items()
        }
        streams = await came_back(client, owed, within_s, scene)
        stages["read back"] = since(began)
        said, homes = streams.pop("gate"), streams.pop("home")
        left = await record(client, folder)
        await client.close()
        report |= {
            "acknowledged": {stream(bucket): one.writes for bucket, one in written.items()},
            "refused": {stream(bucket): one.refused for bucket, one in written.items()},
            "led_before_the_cut": before,
            "bytes_not_synced": {name: sum(files.values()) for name, files in lost.items()},
            "most_not_synced": {
                name: dict(sorted(files.items(), key=lambda item: -item[1])[:MOST_NAMED])
                for name, files in lost.items()
            },
            "streams": streams,
            "gate": said,
            "keeper": journal(folder),
            "record": left,
            "home": homes,
            "servers": {one.name: one.holds() | {"log": one.stuck(marks[one.name])} for one in cluster.servers},
        }
        for name, one in streams.items():
            told_way(name, one, report["keeper"])
        report["back"] = said.split()[:1] == [OPEN.decode()] and all(
            one["leader"] and not one.get("lost") and not one.get("revived") and one.get("takes")
            for one in streams.values()
        )
        if starting is not None:
            report["starters"] = await starting.back(within_s + tasks.AGENTS_S)
            stages["starters back"] = since(began)
            report["tasks"] = tasks.history(starting.tasks_journal, starting.task_ids, cut_at_ms)
        report["leaderless"] = await asyncio.to_thread(leaderless, cluster)
        report["short_of_copies"] = await asyncio.to_thread(short_of_copies, cluster, copies)
        report["back"] = report["back"] and not report["leaderless"]
    except BaseException as error:
        report |= {"ended_by": repr(error), "keeper": journal(folder)}
        report["servers"] = {one.name: one.holds() for one in cluster.servers}
        raise
    finally:
        for writer in writers:
            writer.cancel()
        if starting is not None:
            starting.cut()
        for process in filter(None, [keeping, *serving]):
            ended(process)
        cluster.end()
        (folder / "report.json").write_text(json.dumps(report, indent=2))
        keep(folder)
    return report


def leaderless(cluster: Cluster) -> list[str]:
    view = pages.read({one.name: f"http://127.0.0.1:{one.monitor}" for one in cluster.servers})
    return sorted(one.name for one in view.streams.values() if one.wanted > 1 and not one.leader)


def copies_set(cluster: Cluster) -> dict[str, int]:
    monitors = {one.name: f"http://127.0.0.1:{one.monitor}" for one in cluster.servers}
    return {one.name: one.wanted for one in pages.read(monitors).streams.values()}


def short_of_copies(cluster: Cluster, before: Mapping[str, int], within_s: float = COPIES_S) -> dict[str, str]:
    """The streams that lead without the copies they were set to before the cut, or without a current copy for each
    they are set to, each with what the servers show of it. They are asked again until none is short or the time is
    over, since the servers make a copy anew in the seconds after its stream leads."""
    monitors = {one.name: f"http://127.0.0.1:{one.monitor}" for one in cluster.servers}
    stop = time.monotonic() + within_s
    while True:
        short = {
            one.name: f"set to {one.wanted} copies, {before.get(one.name, one.wanted)} before the cut, held by"
            f" {list(one.holders)}, late {list(one.late)}"
            for one in pages.read(monitors).streams.values()
            if one.leader
            and (one.wanted != before.get(one.name, one.wanted) or len(one.copies) != one.wanted or one.late)
        }
        if not short or time.monotonic() > stop:
            return short
        time.sleep(0.5)


def since(began: float) -> float:
    return round(time.monotonic() - began, 1)


def ended(process: subprocess.Popen[bytes]) -> None:
    """End the process, by force when it does not end by itself, so nothing after it is left undone."""
    process.terminate()
    try:
        process.wait(30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(10)


def keep(folder: Path) -> None:
    """Copy the report, the keeper's log and journal and every server's log, of each at most the last megabyte, to
    where a CI run keeps its evidence; nothing when no such place is named."""
    into = os.environ.get(EVIDENCE)
    if not into:
        return
    target = Path(into) / "power" / f"{folder.parent.name}-{folder.name}"
    kept = [folder / "report.json", folder / "keeper.log", folder / "rescue" / "journal.jsonl"]
    for found in [*kept, *folder.glob("*/server.log"), *folder.glob("starters/*.log")]:
        if found.is_file():
            copy = target / found.relative_to(folder)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(found.read_bytes()[-MOST_KEPT:])


def told(report: dict[str, Any]) -> str:
    lines = [f"{report['scene']}, sync {report['sync']}: {'BACK' if report['back'] else 'NOT BACK'}"]
    steps = [f"{line['step']}: {line['why']}" if "why" in line else line["step"] for line in report["keeper"]]
    lines.append(f"  the gate says {report['gate']!r}; the keeper: {steps}; seconds to each stage: {report['stages']}")
    for name, one in report["streams"].items():
        state = (
            f"led by {one['leader']} after {one['after_s']} s"
            if one["leader"]
            else f"no leader after {one['after_s']} s"
        )
        took = (
            f"{report['acknowledged'][name]} writes acknowledged and {report['refused'][name]} refused before the cut,"
            f" led then by {report['led_before_the_cut'][name] or 'nobody'}"
        )
        kept = (
            f"{len(one.get('lost', []))} acknowledged records lost, {len(one.get('unheld', []))} warm keys without"
            f" the record that reached a disk, {len(one.get('revived', []))} deleted keys back,"
            f" a new record {'taken' if one.get('takes') else 'not taken'}"
        )
        lines.append(f"  {name}: {state}, {one['way']}, {kept}, {took}")
        if history := one.get("history"):
            lines.append(f"    history: {history}")
    for name, one in report["servers"].items():
        held = {key: value for key, value in one.items() if key.startswith("KV_")}
        lines.append(
            f"  {name}: lost {report['bytes_not_synced'][name]} bytes not synced, holds {held}, log {one['log']}"
        )
        lines.append(f"    the files that lost most: {report['most_not_synced'][name]}")
    if "flow_control_answered" in report:
        lines.append(f"  flow control answered by a reader of: {report['flow_control_answered']}")
    if report.get("leaderless"):
        lines.append(f"  with more than one copy and no leader after the way back: {report['leaderless']}")
    if report.get("short_of_copies"):
        lines.append(f"  leading short of their copies after the way back: {report['short_of_copies']}")
    if starters := report.get("starters"):
        lines.append(
            f"  the starters: at work after {starters['at_work_after_s']} s; ended before the cut "
            f"{starters['exits_before_the_cut']}; ended after it {starters['exits']}; not at work "
            f"{starters['not_at_work']}"
        )
    if tasks_found := report.get("tasks"):
        lines.append(
            "  tasks: "
            + "; ".join(
                f"{task} held at the cut: {one['interrupted']}, {one['successors_after_the_cut']} successor(s) "
                f"after it, resumed: {one['resumed']}, one owner at every moment: "
                f"{one['one_owner_at_every_moment']}, working at the end: {one['working_at_the_end']}"
                for task, one in tasks_found.items()
            )
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--scene", choices=sorted(SCENES), default="night")
    parser.add_argument("--within", type=float, default=60.0, help="seconds a record stream may take to lead again")
    parser.add_argument("--cost", type=float, nargs="+", help="measure what a write costs at these writes a second")
    asked = parser.parse_args(argv)
    if asked.cost:
        print(
            json.dumps(
                asyncio.run(cost(asked.folder / asked.scene, SCENES[asked.scene], tuple(asked.cost), 15.0)), indent=2
            )
        )
        return 0
    report = asyncio.run(play(asked.folder / asked.scene, SCENES[asked.scene], asked.within))
    print(told(report), flush=True)
    return 0 if report["back"] else 1


if __name__ == "__main__":
    sys.exit(main())
