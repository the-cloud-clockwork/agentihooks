"""Real servers under writes: the stopped one is removed once nothing speaks against it, and no write is lost."""

import asyncio
import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nkey
from scripts.hive import account_push, auth, nats_grant, nats_trust, server_removal
from scripts.hive.server_removal import Asked, Backup
from tests.events import nats_server
from tests.held_port import reserve_port
from tests.hive.test_account_push_nats import Cluster
from tests.hive.test_nats_grant import SYSTEM_LIMITS, _user_creds

GONE, *STAY = NAMES = tuple(f"swarm-nats-{number}" for number in range(4))
STREAMS = ("busy-a", "busy-b", "busy-c")


@contextmanager
def signed_servers(memory_path: Path, names: tuple[str, ...]) -> Iterator[Cluster]:
    """Signed servers, each with its name as its tag and a small limit on what a client may send at once."""
    operator, system, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), nkey.create(nkey.ACCOUNT)
    trusted = nkey.encode_jwt(
        operator, operator.public, "op", {"type": "operator", "version": 2, "system_account": system.public}
    )
    limits = {"type": "account", "version": 2, "limits": SYSTEM_LIMITS}
    accounts = {
        system.public: nkey.encode_jwt(operator, system.public, "SYS", limits),
        account.public: nats_grant.account_jwt(operator, account, {}),
    }
    holds = [reserve_port() for _ in names]
    listens = [f"127.0.0.1:{hold.getsockname()[1]}" for hold in holds]
    for name, listen in zip(names, listens):
        config = {
            "server_name": name,
            "server_tags": [name],
            "listen": "127.0.0.1:-1",
            "max_control_line": 65536,
            "max_payload": 4096,
            "ports_file_dir": str(memory_path),
            "jetstream": {"store_dir": str(memory_path / f"{name}-js"), "max_file_store": nats_server.STORE_LIMIT},
            "cluster": {"name": "signed", "listen": listen, "routes": [f"nats://{each}" for each in listens]},
            "operator": trusted,
            "system_account": system.public,
            "resolver": {"type": "full", "dir": str(memory_path / f"{name}-jwt")},
            "resolver_preload": accounts,
        }
        (memory_path / f"{name}.conf").write_text(json.dumps(config))
    signer = nats_grant.Signer(operator, account, _user_creds(system, "sys"), "", operator.public)
    cluster = Cluster(signer, memory_path, {}, {})
    try:
        for name in names:
            cluster.start(name)
        yield cluster
    finally:
        for hold in holds:
            hold.close()
        for name in cluster.processes:
            cluster.stop(name)


@pytest.fixture
def four(memory_path: Path) -> Iterator[Cluster]:
    with signed_servers(memory_path, NAMES) as cluster:
        yield cluster


@pytest.fixture
def five(memory_path: Path) -> Iterator[Cluster]:
    with signed_servers(memory_path, (*NAMES, "swarm-nats-4")) as cluster:
        yield cluster


def staying(cluster: Cluster) -> tuple[str, ...]:
    return tuple(name for name in cluster.processes if name != GONE)


def asked(stay: tuple[str, ...] = tuple(STAY)) -> Asked:
    yesterday = datetime.now(UTC) - timedelta(days=1)
    return Asked(GONE, stay, (Backup("records-backup", f"0 0 {yesterday.day} {yesterday.month} *"),))


async def client(four: Cluster, **options: Any) -> Any:
    library: Any = import_module("nats")
    login = nats_trust.service_creds(four.signer.account, {"user": "writer"})
    signed: Any = import_module("scripts.events.nats").auth_options(login)
    urls = [four.urls[name] for name in staying(four)]
    return await library.connect(urls, max_reconnect_attempts=-1, reconnect_time_wait=0.1, **signed, **options)


async def again(call: Any) -> Any:
    """Servers that just started or lost one refuse until they have a leader."""
    until = asyncio.get_running_loop().time() + 40
    while True:
        try:
            return await call()
        except Exception:
            if asyncio.get_running_loop().time() > until:
                raise
            await asyncio.sleep(0.2)


async def until_led(client: Any) -> None:
    """Until the group has a leader nobody answers, and a longer request would wait its whole time for nothing."""
    await again(client.jetstream(timeout=0.5).account_info)


async def decides(client: Any) -> None:
    """The group agrees on one more thing; without that it shows a stopped member as current for ten seconds more."""
    await until_led(client)
    stream = STREAMS[0]
    await again(lambda: client.jetstream(timeout=5).pull_subscribe(f"{stream}.>", "later", stream=stream))


async def more_written(acked: dict[str, dict[int, str]]) -> bool:
    """Whether every writer gets a write in that it sent from now on; the one it already sent does not count."""
    enough = {name: len(taken) + 2 for name, taken in acked.items()}
    until = asyncio.get_running_loop().time() + 9
    while any(len(acked[name]) < enough[name] for name in acked):
        if asyncio.get_running_loop().time() > until:
            return False
        await asyncio.sleep(0.05)
    return True


async def removal(four: Cluster, confirm: str = "") -> str:
    """What the command says: what it printed first, then its result or its refusal."""
    said: list[str] = []
    signer = replace(four.signer, url=four.urls[STAY[0]])
    try:
        said.append(await asyncio.to_thread(server_removal.run, signer, asked(staying(four)), confirm, said.append))
    except auth.HiveError as error:
        said.append(str(error))
    return "\n".join(said)


async def until_said(four: Cluster, *wanted: str) -> str:
    said = ""
    for _ in range(150):
        said = await removal(four)
        if any(one in said for one in wanted):
            return said
        await asyncio.sleep(0.2)
    raise AssertionError(f"never said {wanted!r}, last:\n{said}")


async def write(js: Any, name: str, acked: dict[int, str], stop: asyncio.Event) -> None:
    number = 0
    while not stop.is_set():
        text = f"{name}-{number}"
        try:
            told = await js.publish(f"{name}.k", text.encode(), timeout=2, headers={"Nats-Msg-Id": text})
        except Exception:
            await asyncio.sleep(0.05)
            continue
        acked[told.seq] = text
        number += 1
        await asyncio.sleep(0.02)


async def removed(cluster: Cluster) -> str:
    """What the command says once it removed the server; until then it may only say that nothing was changed."""
    said = ""
    for _ in range(20):
        if f"removed {GONE}" in (said := await removal(cluster, GONE)):
            return said
        assert "stays, nothing was changed" in said, said
        await asyncio.sleep(0.2)
    raise AssertionError(f"never removed, last:\n{said}")


async def all_kept(js: Any, acked: dict[str, dict[int, str]]) -> None:
    for name in STREAMS:
        assert acked[name]
        for seq, text in acked[name].items():
            assert (await again(lambda: js.get_msg(name, seq))).data.decode() == text


async def leaves(four: Cluster) -> None:
    from nats.js.api import Placement

    timings = {}
    started = time.monotonic()
    writer = await client(four)
    js = writer.jetstream(timeout=5)
    there = Placement(tags=[GONE])
    await until_led(writer)
    timings["initial_leader"] = time.monotonic() - started
    await again(lambda: js.add_stream(name="only-there", subjects=["only.>"], placement=there))
    said = await until_said(four, f"the group does not show {GONE} as stopped", f"{GONE} leads the group")
    assert f"{GONE} answers" in said

    four.stop(GONE)
    await until_led(writer)
    for name in STREAMS:
        await again(lambda: js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=3))
        await again(lambda: js.pull_subscribe(f"{name}.>", "reader", stream=name))
    stop, acked = asyncio.Event(), {name: dict[int, str]() for name in STREAMS}
    writers = [asyncio.create_task(write(js, name, acked[name], stop)) for name in STREAMS]
    try:
        only = "stays, nothing was changed:\n  no running server holds the stream only-there"
        assert (await until_said(four, only)).endswith(only)
        assert only in await removal(four, GONE)

        four.start(GONE)
        await again(lambda: js.delete_stream("only-there"))
        four.stop(GONE)
        started = time.monotonic()
        for name in STAY:
            four.stop(name)
        for name in STAY:
            four.start(name)
        timings["restart_processes"] = time.monotonic() - started
        await writer.close()
        stop.set()
        await asyncio.gather(*writers)
        stop.clear()
        writer = await client(four)
        js = writer.jetstream(timeout=5)
        writers = [asyncio.create_task(write(js, name, acked[name], stop)) for name in STREAMS]
        started = time.monotonic()
        await until_led(writer)
        timings["restart_leader"] = time.monotonic() - started
        if folder := os.environ.get("PROOF_REPORT_DIR"):
            report = Path(folder) / "nats-startup.json"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps({"seconds": timings}))

        alone = f"nothing was changed:\n  the group knows {GONE} by its number {server_removal.member_id(GONE)} alone"
        await until_said(four, alone)
        assert alone in await removal(four, GONE)
        four.start(GONE)
        await until_said(four, f"  {GONE}: current")
        four.stop(GONE)
        await decides(writer)

        free = f"nothing speaks against it: --confirm {GONE} would remove it and leave {', '.join(STAY)}"
        said = await until_said(four, free)
        assert "the group of 4, 3 must agree:" in said
        assert f"  {GONE}: stopped" in said

        backup = await client(four, name="records-backup")
        assert "the backup records-backup runs" in await removal(four, GONE)
        await backup.close()

        await until_said(four, free)
        said = await removed(four)
        assert "the group of 3, 2 must agree:" in said
        assert GONE not in said.split(f"removed {GONE}\n")[1]
        await until_said(four, f"{GONE} is no member of the group")
        assert "stays, nothing was changed" in await removal(four, GONE)

        four.stop(STAY[1])
        assert await more_written(acked), "two of three do not take writes"
        four.start(STAY[1])
    finally:
        stop.set()
        await asyncio.gather(*writers)
    await all_kept(js, acked)
    await writer.close()


async def one_of_five_leaves(five: Cluster) -> None:
    writer = await client(five)
    js = writer.jetstream(timeout=5)
    await until_led(writer)
    five.stop(GONE)
    await until_led(writer)
    for name in STREAMS:
        await again(lambda: js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=3))
        await again(lambda: js.pull_subscribe(f"{name}.>", "reader", stream=name))
    stop, acked = asyncio.Event(), {name: dict[int, str]() for name in STREAMS}
    writers = [asyncio.create_task(write(js, name, acked[name], stop)) for name in STREAMS]
    try:
        stay = staying(five)
        said = await until_said(five, f"--confirm {GONE} would remove it and leave {', '.join(stay)}")
        assert "the group of 5, 3 must agree:" in said
        assert f"  {GONE}: stopped" in said
        said = await removed(five)
        assert "the group of 4, 3 must agree:" in said
        assert GONE not in said.split(f"removed {GONE}\n")[1]
        five.stop(stay[1])
        assert await more_written(acked), "three of four do not take writes"
        five.start(stay[1])
    finally:
        stop.set()
        await asyncio.gather(*writers)
    await all_kept(js, acked)
    await writer.close()


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_a_stopped_server_is_removed_once_under_writes(four: Cluster, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_removal, "HELD_S", 5.0)
    asyncio.run(leaves(four))


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_a_stopped_server_of_five_is_removed_and_four_take_writes(
    five: Cluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_removal, "HELD_S", 5.0)
    asyncio.run(one_of_five_leaves(five))


class Silent:
    """A system login whose removal request nobody answers."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def request(self, subject: str, payload: bytes, timeout: float) -> Any:
        self.sent.append(subject)
        raise TimeoutError


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_a_removal_without_an_answer_is_not_sent_again() -> None:
    system, nobody = Silent(), None
    signer: Any = nobody
    reader = server_removal.Reader(system, nobody, signer, asked())
    with pytest.raises(auth.HiveError, match=r"sent once and has no answer \(TimeoutError\)$"):
        asyncio.run(reader.remove())
    assert system.sent == [server_removal.REMOVE]
    assert account_push.PING not in system.sent
