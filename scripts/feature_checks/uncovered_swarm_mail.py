"""Live check that the installed inbox publisher sends the mail of a swarm its login covers and nothing for a swarm the
login does not cover, asked over an in memory bus with a login made for the check."""

from typing import Any
from unittest.mock import patch

SWARM, UNCOVERED = "probe", "uncovered"


def _login() -> str:
    from scripts.events import nkey
    from scripts.hive import nats_grant

    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    claims = nats_grant.member_claims(user.public, (SWARM,), member="probe")
    return nkey.creds(nkey.encode_jwt(account, user.public, "probe", claims), user.seed)


def stays_off() -> bool:
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.inbox import bus
    from scripts.inbox.store import Item

    shared: Any = memory.open_bus(BusConfig())
    config = BusConfig(backend="nats", credentials=_login(), scoped=True, provision=False)
    with patch.object(bus, "open_bus", return_value=shared), patch.object(bus, "OPEN_WAIT_S", 30.0):
        publisher = bus._publisher.__wrapped__(config)  # pyright: ignore[reportPrivateUsage]
        for swarm in (UNCOVERED, SWARM):
            publisher.publish(Item(swarm, "sender", f"eng-1@{swarm}", "probe", "pending", 1, 1))
    return {event.swarm for _, event in shared.events.entries} == {SWARM}
