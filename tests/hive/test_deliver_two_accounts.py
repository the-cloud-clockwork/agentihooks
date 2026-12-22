"""Throwaway: whether a hive in an account of its own, which imports the streams' subjects as services, can still make
the server publish on a subject it may not publish on, and whether its ordinary reads and writes still work."""

import asyncio
import json
import subprocess
import warnings
from pathlib import Path
from typing import Any

import pytest

from tests.events import nats_server
from tests.hive.test_deliver_elsewhere import binaries as binaries
from tests.hive.test_deliver_elsewhere import server as server

STREAM = "KV_swarm-records"
OWN = "$KV.swarm-records.k.agentihooks.hive.m1"
TARGETS = ("$KV.swarm-login-records.k.agentihooks-hive.nats-revoked", "$KV.swarm-records._gate")
SERVICES = (
    f"$JS.API.STREAM.INFO.{STREAM}",
    f"$JS.API.STREAM.MSG.GET.{STREAM}",
    f"$JS.API.DIRECT.GET.{STREAM}",
    f"$JS.API.CONSUMER.CREATE.{STREAM}",
    "$KV.swarm-records.>",
)
CONFIG = {
    "deliver_policy": "last_per_subject",
    "ack_policy": "none",
    "filter_subjects": [OWN],
    "inactive_threshold": 5_000_000_000,
    "mem_storage": True,
    "num_replicas": 1,
}


def _config(folder: Path, port: int) -> Path:
    allowed = [*SERVICES[:4], OWN, "$JS.API.INFO"]
    exports = [{"service": subject, "accounts": ["HIVES"], "response_type": "stream"} for subject in SERVICES]
    imports = [{"service": {"account": "DATA", "subject": subject}} for subject in SERVICES]
    hive = {"user": "hive", "password": "h", "permissions": {"publish": allowed, "subscribe": ["_INBOX.>"]}}
    accounts = {
        "DATA": {"jetstream": "enabled", "users": [{"user": "hub", "password": "a"}], "exports": exports},
        "HIVES": {"users": [hive], "imports": imports},
    }
    path = folder / "nats.json"
    path.write_text(
        json.dumps(
            {"host": "127.0.0.1", "port": port, "jetstream": {"store_dir": str(folder / "js")}, "accounts": accounts}
        )
    )
    return path


async def _taken(heard: Any, wait_s: float) -> list[bytes]:
    import nats as nats_client

    found: list[bytes] = []
    while True:
        try:
            found.append((await heard.next_msg(timeout=wait_s)).data[:60])
        except nats_client.errors.TimeoutError:
            return found


@pytest.mark.timeout(120)
@pytest.mark.parametrize("target", TARGETS)
def test_a_hive_in_an_account_of_its_own(tmp_path: Path, server: str, target: str) -> None:
    import nats as nats_client
    from nats.js import api
    from nats.js.errors import NotFoundError

    port = nats_server.free_port()
    process = subprocess.Popen(
        [nats_server.binary(), "-c", str(_config(tmp_path, port))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    said: list[str] = []

    async def act() -> None:
        url, errors = f"nats://127.0.0.1:{port}", list[str]()

        async def refused(error: Exception) -> None:
            errors.append(str(error))

        hub = await nats_client.connect(url, user="hub", password="a")
        hive = await nats_client.connect(url, user="hive", password="h", error_cb=refused)
        try:
            js = hub.jetstream()
            for bucket in ("swarm-records", "swarm-login-records"):
                await js.add_stream(
                    api.StreamConfig(
                        name=f"KV_{bucket}",
                        subjects=[f"$KV.{bucket}.>"],
                        max_msgs_per_subject=1,
                        allow_atomic=True,
                        allow_direct=True,
                        allow_msg_ttl=True,
                    )
                )
            stored = json.loads((await hive.request(OWN, b"forged", timeout=2)).data)
            said.append(f"server {hub.connected_server_version}; its own store: {stored}")
            asked = {
                "read": (f"$JS.API.STREAM.MSG.GET.{STREAM}", {"last_by_subj": OWN}),
                "direct read": (f"$JS.API.DIRECT.GET.{STREAM}", {"last_by_subj": OWN}),
                "direct read of many": (f"$JS.API.DIRECT.GET.{STREAM}", {"multi_last": [OWN]}),
            }
            for way, (subject, body) in asked.items():
                own = await hive.subscribe(hive.new_inbox())
                await hive.publish(subject, json.dumps(body).encode(), reply=own.subject)
                said.append(f"{way}, own inbox: {await _taken(own, 1)}")
            own = await hive.subscribe(hive.new_inbox())
            wanted = {"stream_name": STREAM, "config": {**CONFIG, "deliver_subject": own.subject}}
            try:
                answer = await hive.request(f"$JS.API.CONSUMER.CREATE.{STREAM}", json.dumps(wanted).encode(), timeout=2)
                created = json.loads(answer.data).get("error") or "created"
            except Exception as error:
                created = type(error).__name__
            said.append(f"consumer to its own inbox: {created}, got {await _taken(own, 1)}")

            heard = await hub.subscribe(target)
            await hub.flush()
            errors.clear()
            for way, (subject, body) in asked.items():
                await hive.publish(subject, json.dumps(body).encode(), reply=target)
                await hive.flush()
                said.append(f"{way}, reply elsewhere: arrived {await _taken(heard, 1)}")
            await hive.publish(OWN, b"forged", reply=target)
            await hive.flush()
            said.append(f"store, answer elsewhere: arrived {await _taken(heard, 1)}")
            wanted = {"stream_name": STREAM, "config": {**CONFIG, "deliver_subject": target}}
            await hive.publish(f"$JS.API.CONSUMER.CREATE.{STREAM}", json.dumps(wanted).encode())
            await hive.flush()
            said.append(f"consumer elsewhere: arrived {await _taken(heard, 1)}")
            try:
                kept = await js.get_msg(f"KV_{target.split('.')[1]}", subject=target)
                said.append(f"in the end STORED {(kept.data or b'')[:60]!r}")
            except NotFoundError:
                said.append("in the end nothing stored")
            said.append(f"refusals {errors}")
        finally:
            await hive.close()
            await hub.close()

    try:
        nats_server.wait_listening(port, process)
        asyncio.run(act())
    finally:
        process.terminate()
        process.wait(10)
        warnings.warn(f"TWO ACCOUNTS | to {target} | " + " | ".join(said), stacklevel=1)
