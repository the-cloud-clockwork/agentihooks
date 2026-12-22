"""Throwaway: whether the server publishes for a login on a subject the login itself may not publish on."""

import asyncio
import hashlib
import json
import os
import tarfile
import urllib.request
import warnings
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import nats_grant
from tests.hive.test_nats_grant import _signed, _user_creds
from tests.hive.test_nats_grant import signer as signer

RELEASE = "https://github.com/nats-io/nats-server/releases/download"
SHA = {
    "2.15.0": "5d2c51caca950333aba84911df7d377f826f3a59ec36061c6539105084f65c92",
    "2.15.1": "bf5edc7b1ce98e885c368cb43a886eb148dc5d0551d99f3cf6141fb5e1954c70",
}
WEBHOOK = [
    "$JS.API.STREAM.INFO.KV_hub-github",
    "$JS.API.STREAM.MSG.GET.KV_hub-github",
    "$JS.API.CONSUMER.CREATE.KV_hub-github",
    "$KV.hub-github.>",
]
BUCKETS = ("hub-github", "hives", "swarm-records", "swarm-login-records")
LOGIN_KEY = "$KV.swarm-login-records.k.agentihooks-hive.nats-revoked"
CASES = [
    ("webhook", "hub-github", "$KV.hub-github.pull", "$KV.hives.other"),
    ("webhook", "hub-github", "$KV.hub-github.pull", LOGIN_KEY),
    ("webhook", "hub-github", "$KV.hub-github.pull", "swarm.proof.slots"),
    ("hive", "swarm-records", "$KV.swarm-records.k.agentihooks.hive.m1", LOGIN_KEY),
    ("hive", "swarm-records", "$KV.swarm-records.k.agentihooks.hive.m1.quota", LOGIN_KEY),
    ("hive", "swarm-records", "$KV.swarm-records.k.agentihooks.hive.m1.quota", "$KV.hives.other"),
    ("hive", "swarm-records", "$KV.swarm-records.k.agentihooks.hive.m1.quota", "$KV.swarm-records._gate"),
    ("hive", "hives", "$KV.hives.m1", "$KV.swarm-records._gate"),
]


@pytest.fixture(scope="session")
def binaries(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for version, digest in SHA.items():
        name = f"nats-server-v{version}-linux-amd64"
        folder = tmp_path_factory.mktemp(version)
        archive = folder / "server.tar.gz"
        with urllib.request.urlopen(f"{RELEASE}/v{version}/{name}.tar.gz", timeout=60) as answer:
            archive.write_bytes(answer.read())
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
        with tarfile.open(archive) as held:
            held.extract(f"{name}/nats-server", folder, filter="data")
        found[version] = folder / name
    return found


@pytest.fixture(autouse=True, params=SHA)
def server(request: pytest.FixtureRequest, binaries: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("PATH", f"{binaries[request.param]}{os.pathsep}{os.environ['PATH']}")
    yield request.param


async def _streams(js: Any) -> None:
    from nats.js import api

    for bucket in BUCKETS:
        await js.add_stream(
            api.StreamConfig(
                name=f"KV_{bucket}",
                subjects=[f"$KV.{bucket}.>"],
                max_msgs_per_subject=1,
                discard=api.DiscardPolicy.NEW,
                deny_delete=True,
                allow_atomic=True,
                allow_direct=True,
                allow_msg_ttl=True,
            )
        )
    await js.add_stream(name="SLOTS", subjects=["swarm.*.slots"])


def _requests(bucket: str, own: str, target: str) -> dict[str, tuple[str, dict[str, Any] | None, bool]]:
    """Per way: the subject asked, the body, and whether the answer itself is to go to the target."""
    stream = f"KV_{bucket}"
    config = {
        "deliver_policy": "last_per_subject",
        "ack_policy": "none",
        "filter_subjects": [own],
        "deliver_subject": target,
        "inactive_threshold": 5_000_000_000,
        "mem_storage": True,
        "num_replicas": 1,
    }
    return {
        "consumer": (f"$JS.API.CONSUMER.CREATE.{stream}", {"stream_name": stream, "config": config}, False),
        "read, reply elsewhere": (f"$JS.API.STREAM.MSG.GET.{stream}", {"last_by_subj": own}, True),
        "direct read, reply elsewhere": (f"$JS.API.DIRECT.GET.{stream}", {"last_by_subj": own}, True),
        "direct read of many, reply elsewhere": (f"$JS.API.DIRECT.GET.{stream}", {"multi_last": [own]}, True),
        "store, answer elsewhere": (own, None, True),
    }


@pytest.mark.timeout(120)
@pytest.mark.parametrize(("login", "bucket", "own", "target"), CASES)
def test_where_the_server_publishes(
    signer: nats_grant.Signer, server: str, login: str, bucket: str, own: str, target: str
) -> None:
    import nats as nats_client
    from nats.js.errors import NotFoundError

    from scripts.events.nats import auth_options

    if login == "hive":
        credentials = nats_grant.mint(replace(signer, member_swarms={"m1": ("rig",)}), "m1")
    else:
        claims = {"pub": {"allow": WEBHOOK}, "sub": {"allow": ["_INBOX.>"]}}
        credentials = _signed(signer, "webhook", {**nats_grant.user_claims(), **claims})
    said: list[str] = []

    async def act() -> None:
        errors: list[str] = []

        async def refused(error: Exception) -> None:
            errors.append(str(error))

        hub = await nats_client.connect(signer.url, **auth_options(_user_creds(signer.account, "hub")))
        nc = await nats_client.connect(signer.url, error_cb=refused, **auth_options(credentials))
        try:
            js = hub.jetstream()
            await _streams(js)
            heard = await hub.subscribe(target)
            await hub.flush()
            try:
                await nc.jetstream().publish(own, b"forged", headers={"X-Chosen": "yes"})
            except Exception as error:
                await hub.jetstream().publish(own, b"forged", headers={"X-Chosen": "yes"})
                said.append(f"its own store failed: {type(error).__name__} {errors}, stored by the hub instead")
                errors.clear()
            await nc.publish(target, b"direct")
            await nc.flush()
            await asyncio.sleep(0.3)
            assert errors and "violation" in errors[0], (target, errors)
            said.append(f"server {hub.connected_server_version}; its own publish there is refused")
            for way, (subject, body, elsewhere) in _requests(bucket, own, target).items():
                errors.clear()
                payload = b"forged" if body is None else json.dumps(body).encode()
                answer = ""
                if elsewhere:
                    await nc.publish(subject, payload, reply=target)
                    await nc.flush()
                else:
                    try:
                        reply = json.loads((await nc.request(subject, payload, timeout=2)).data)
                        answer = f"answer {reply.get('error') or 'created'}, "
                    except Exception as error:
                        answer = f"no answer ({type(error).__name__}), "
                try:
                    message = await heard.next_msg(timeout=1.5)
                    arrived = f"ARRIVED {message.data[:60]!r}"
                except nats_client.errors.TimeoutError:
                    arrived = "nothing arrived"
                stored = "no stream"
                if target.startswith("$KV.") or target.endswith(".slots"):
                    held = "SLOTS" if target.endswith(".slots") else f"KV_{target.split('.')[1]}"
                    try:
                        kept = await js.get_msg(held, subject=target)
                        stored = f"STORED {(kept.data or b'')[:60]!r} at {kept.seq} with {sorted(kept.headers or {})}"
                    except NotFoundError:
                        stored = "nothing stored"
                said.append(f"{way}: {answer}{arrived}, {stored}, refusals {errors}")
        finally:
            await nc.close()
            await hub.close()

    asyncio.run(act())
    warnings.warn(f"ELSEWHERE | {login} from {own} to {target} | " + " | ".join(said), stacklevel=1)
