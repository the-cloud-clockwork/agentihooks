"""Throwaway: one of three JetStream servers loses its volume and comes back empty, while clients read and write."""

import asyncio
import faulthandler
import hashlib
import json
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import warnings
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.js.api import ConsumerConfig, StreamConfig

from . import nats_server

STREAMS, MESSAGES, BODY = 60, 1_500, b"x" * 1_000
OUT_S = 15


class Server:
    def __init__(self, root: Path, number: int, client: int, monitor: int, route: int, routes: list[str]) -> None:
        self.store, self.url, self.monitor = root / f"store-{number}", f"nats://127.0.0.1:{client}", monitor
        self.config = root / f"server-{number}.conf"
        self.config.write_text(
            json.dumps(
                {
                    "server_name": f"rig-{number}",
                    "listen": f"127.0.0.1:{client}",
                    "http": f"127.0.0.1:{monitor}",
                    "lame_duck_grace_period": "2s",
                    "lame_duck_duration": "30s",
                    "jetstream": {"store_dir": str(self.store)},
                    "cluster": {"name": "rig", "listen": f"127.0.0.1:{route}", "routes": routes},
                }
            )
        )
        self.process: Any = None

    def start(self) -> None:
        self.process = subprocess.Popen(
            [nats_server.binary(), "-c", str(self.config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

    def stop(self, how: int = signal.SIGTERM) -> None:
        self.process.send_signal(how)
        self.process.wait(60)

    def streams(self) -> dict[str, int]:
        page = f"http://127.0.0.1:{self.monitor}/jsz?accounts=1&streams=1"
        with urllib.request.urlopen(page, timeout=5) as answer:
            found = json.loads(answer.read())
        return {
            one["name"]: one["state"]["messages"]
            for account in found.get("account_details") or []
            for one in account.get("stream_detail") or []
        }


async def _until(ready: Any, seconds: float = 120) -> float:
    began = time.monotonic()
    while True:
        try:
            if await ready():
                return time.monotonic() - began
        except Exception:
            if time.monotonic() - began > seconds:
                raise
        assert time.monotonic() - began < seconds
        await asyncio.sleep(0.05)


async def _made(js: Any, name: str, copies: int) -> None:
    async def made() -> bool:
        await js.add_stream(StreamConfig(name=name, subjects=[f"{name}.>"]), num_replicas=copies)
        return True

    await _until(made)


async def _current(js: Any, names: list[str]) -> bool:
    for name in names:
        info = await js.stream_info(name)
        others = info.cluster.replicas or []
        if len(others) != 2 or not all(one.current and not one.offline for one in others):
            return False
    return True


async def _digest(js: Any, name: str) -> str:
    found, state = hashlib.sha256(), (await js.stream_info(name)).state
    for number in (state.first_seq, (state.first_seq + state.last_seq) // 2, state.last_seq):
        message = await js.get_msg(name, number)
        found.update(f"{message.subject}{message.seq}".encode() + (message.data or b""))
    return f"{state.messages} {state.last_seq} {found.hexdigest()[:12]}"


class Client:
    """Writes to one stream and reads another over and over, as our clients do, and notes every gap and error."""

    def __init__(self, name: str, url: str, urls: list[str]) -> None:
        self.name, self.url, self.urls = name, url, urls
        self.good: list[float] = []
        self.errors: list[str] = []
        self.done = False

    async def run(self) -> None:
        nc = await nats_py.connect(
            [self.url, *self.urls], dont_randomize=True, max_reconnect_attempts=-1, reconnect_time_wait=2
        )
        js = nc.jetstream(timeout=5)
        while not self.done:
            try:
                await js.publish("S0.live", b"live")
                await js.get_msg("S1", 1)
                self.good.append(time.monotonic())
            except Exception as error:
                self.errors.append(f"{type(error).__name__}: {error}"[:80])
            await asyncio.sleep(0.05)
        await nc.close()

    def said(self) -> str:
        gap = max((b - a for a, b in zip(self.good, self.good[1:])), default=0)
        return f"{self.name}: {len(self.good)} rounds, longest gap {gap:.1f} s, errors {len(self.errors)} {sorted(set(self.errors))[:3]}"


async def _scenario(servers: list[Server], said: list[str]) -> None:
    nc = await nats_py.connect(servers[0].url, max_reconnect_attempts=-1)
    js, kept = nc.jetstream(timeout=10), [f"S{number}" for number in range(STREAMS)]
    for name in kept:
        await _made(js, name, 3)
    singles: list[str] = []
    while len(singles) < 2:
        name = f"ONE{len(singles)}x{time.monotonic_ns()}"
        await _made(js, name, 1)
        if (await js.stream_info(name)).cluster.leader == "rig-2":
            singles.append(name)
        else:
            await js.delete_stream(name)
    raised, alone = singles
    for name in (*kept, *singles):
        await asyncio.gather(*(js.publish(f"{name}.m", BODY) for _ in range(MESSAGES)))
    await js.add_consumer("S2", ConsumerConfig(durable_name="worker", ack_policy="explicit"))
    pull = await js.pull_subscribe("", durable="worker", stream="S2")
    for message in await pull.fetch(100, timeout=5):
        await message.ack_sync()

    config = (await js.stream_info(raised)).config
    config.num_replicas = 3
    await js.update_stream(config)
    said.append(
        f"one stream of {MESSAGES} messages from 1 to 3 copies in {await _until(lambda: _current(js, [raised])):.1f} s"
    )
    safe = [*kept[1:], raised]
    before = {name: await _digest(js, name) for name in (*safe, alone)}

    clients = [Client("client on another server", servers[0].url, [s.url for s in servers])]
    clients.append(Client("client on the server that leaves", servers[2].url, [s.url for s in servers]))
    tasks = [asyncio.create_task(client.run()) for client in clients]
    await asyncio.sleep(3)
    began = time.monotonic()
    await asyncio.to_thread(servers[2].stop, signal.SIGUSR2)
    said.append(f"left after {time.monotonic() - began:.1f} s with its leaders handed over")
    await asyncio.sleep(OUT_S)
    shutil.rmtree(servers[2].store)
    servers[2].start()
    took = await _until(lambda: _current(js, [*kept, raised]))
    said.append(
        f"{len(kept) + 1} streams of {(len(kept) + 1) * MESSAGES * 1_000 / 1e6:.0f} MB back at three current copies in {took:.1f} s"
    )
    after = {name: await _digest(js, name) for name in (*safe, alone)}
    said.append(
        f"unchanged {sum(before[n] == after[n] for n in safe)} of {len(safe)}; the one copy stream was {before[alone]}, is {after[alone]}"
    )
    await asyncio.sleep(3)
    for client in clients:
        client.done = True
    await asyncio.gather(*tasks)
    said += [client.said() for client in clients]
    held = servers[2].streams()
    said.append(
        f"on the new volume {sum(held.get(name) == MESSAGES for name in safe)} of {len(safe)} streams are whole"
    )
    info = await js.consumer_info("S2", "worker")
    said.append(f"consumer: confirmed up to {info.ack_floor.stream_seq}, open {info.num_pending}")
    await asyncio.to_thread(servers[1].stop)
    await _until(lambda: _digest(js, "S3"))
    again = {name: await _digest(js, name) for name in safe}
    said.append(
        f"with another server gone afterwards, unchanged {sum(before[n] == again[n] for n in safe)} of {len(safe)}"
    )
    await nc.close()


class Said(list[str]):
    def append(self, line: str) -> None:
        super().append(line)
        print(f"{time.monotonic():.0f} {line}", flush=True)

    def __iadd__(self, lines: Any) -> "Said":
        for line in lines:
            self.append(line)
        return self


def main(root: Path) -> None:
    faulthandler.dump_traceback_later(270, exit=True)
    ports = [nats_server.free_port() for _ in range(9)]
    routes = [f"nats://127.0.0.1:{port}" for port in ports[6:]]
    servers = [Server(root, n, ports[n], ports[3 + n], ports[6 + n], routes) for n in range(3)]
    try:
        for server in servers:
            server.start()
        asyncio.run(_scenario(servers, Said()))
    finally:
        for server in servers:
            server.process.kill()
        print("ENDED", flush=True)


@pytest.mark.timeout(330)
def test_a_server_comes_back_on_an_empty_volume(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "tests.events.test_replace_server", str(tmp_path)]
    with (tmp_path / "said").open("w") as said:
        subprocess.run(command, stdout=said, stderr=subprocess.STDOUT, timeout=300)
    text = (tmp_path / "said").read_text()
    warnings.warn("REPLACE SERVER | " + text[-6000:].replace("\n", " | "), stacklevel=1)
    assert "ENDED" in text, text[-6000:]
    assert "with another server gone afterwards" in text, text[-6000:]


if __name__ == "__main__":
    main(Path(sys.argv[1]))
