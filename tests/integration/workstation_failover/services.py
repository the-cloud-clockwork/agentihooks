import asyncio
import hashlib
import os
import socket
import time
import urllib.request
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

from scripts import herdr_host


async def bus() -> dict[str, str]:
    import nats
    from nats.aio.client import Client
    from nats.aio.subscription import Subscription

    client = await cast(Callable[..., Awaitable[Client]], nats.connect)("nats://nats:4222", connect_timeout=3)
    subject = f"failover.{uuid.uuid4().hex}"
    try:
        subscription = await cast(Callable[[str], Awaitable[Subscription]], client.subscribe)(subject)
        await client.flush()
        await client.publish(subject, subject.encode())
        await client.flush()
        received = await subscription.next_msg(timeout=3)
        if received.data != subject.encode():
            raise RuntimeError("bus roundtrip payload changed")
        return {"endpoint": "nats://nats:4222", "receipt": received.data.decode()}
    finally:
        await client.close()


def services() -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while True:
        try:
            with urllib.request.urlopen("http://cluster:8765/healthz", timeout=3) as response:
                content = response.read()
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
    home = Path("/tmp/herdr")
    home.mkdir(exist_ok=True)
    environ: dict[str, str] = {**os.environ, "HOME": str(home), "XDG_RUNTIME_DIR": str(home)}
    herdr_host.ensure_server(environ)
    if not herdr_host.server_running(environ):
        raise RuntimeError("independent herdr server did not answer")
    return {
        "ledger": {"endpoint": "http://cluster:8765/healthz", "receipt": hashlib.sha256(content).hexdigest()},
        "bus": asyncio.run(bus()),
        "herdr": {
            "endpoint": herdr_host.server_socket(environ),
            "receipt": f"herdr answered on {socket.gethostname()}",
        },
    }


def cluster() -> None:
    from scripts.swarm_ledger import run

    run(["serve", "--serve"])


if __name__ == "__main__":
    cluster()
