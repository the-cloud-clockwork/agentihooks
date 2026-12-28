"""What a hive login's requests carry between the message servers beside their own bytes."""

import asyncio
from collections import defaultdict
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import auth, nats_grant, nats_layout
from tests.hive.test_account_push_nats import Cluster
from tests.hive.test_account_push_nats import admin as admin
from tests.hive.test_account_push_nats import three as three
from tests.hive.test_nats_accounts_server import _connected  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_nats_grant import _user_creds  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_nats_layout import LAYOUT

pytestmark = pytest.mark.unit

RECORDS = "KV_swarm-records"
KEY = "$KV.swarm-records.k.a"


async def _ask(client: Any, api: str) -> None:
    js = client.jetstream(prefix=api, timeout=5)
    await js.get_last_msg("KV_hives", "$KV.hives.a")
    for subject, body in (
        (f"{api}.DIRECT.GET.{RECORDS}", b'{"last_by_subj":"$KV.swarm-records.k.a"}'),
        (f"{api}.CONSUMER.MSG.NEXT.{RECORDS}.reader", b'{"batch":1,"no_wait":true}'),
        (KEY, b"value"),
    ):
        try:
            await client.request(subject, body, timeout=2)
        except Exception as error:
            print(subject, type(error).__name__)


def test_measure(three: Cluster, admin: Any) -> None:
    three.leader()
    names = {name: auth.mint(admin, name)["id"] for name in ("root", "stays", "moved")}
    swarms = dict.fromkeys(names.values(), ("rig", "rig-two"))
    signer = replace(
        three.signer, member_swarms=swarms, accounts=nats_layout.parse(LAYOUT), moved=frozenset({names["moved"]})
    )
    nats_grant.push_listed(admin, signer)
    logins = {name: nats_grant.mint(signer, member, True, name == "root") for name, member in names.items()}
    seen: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))

    async def act() -> None:
        owner = await _connected(three.urls["one"], _user_creds(signer.account, "owner"))
        watcher = await _connected(three.urls["three"], signer.system_credentials)
        now = ""

        async def heard(message: Any) -> None:
            size = sum(len(key) + len(value) for key, value in (message.headers or {}).items())
            seen[now][".".join(message.subject.split(".")[:5])].append(size)

        js = owner.jetstream()
        for bucket in ("hives", "swarm-records"):
            await js.add_stream(name=f"KV_{bucket}", subjects=[f"$KV.{bucket}.>"], num_replicas=3, allow_direct=True)
        await js.publish("$KV.hives.a", b"a")
        await js.publish(KEY, b"a")
        await js.add_consumer(RECORDS, durable_name="reader", ack_policy="none")
        await watcher.subscribe("$JS.API.>", cb=heard)
        await watcher.flush()
        await asyncio.sleep(1)
        for name, credentials in logins.items():
            now = name
            client = await _connected(three.urls["two"], credentials)
            await _ask(client, "JS.swarm.API" if name == "moved" else "$JS.API")
            await asyncio.sleep(1)
            await client.close()
        await owner.close()
        await watcher.close()

    asyncio.run(act())
    sizes = {name: len(credentials) for name, credentials in logins.items()}
    pytest.fail(f"grants {sizes} heard { ({name: dict(found) for name, found in seen.items()}) }")
