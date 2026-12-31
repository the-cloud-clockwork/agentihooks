"""Live check that a hive member learns the held login slots from the hub, over a stand in hub and made up machines and
logins. It signs nobody in and asks no server."""

from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts import master_claude_login as login
from scripts.events.config import BusConfig
from scripts.hive import machine, registry, scope
from scripts.hub import slots
from scripts.routing import login_clock_holders as holders
from scripts.storage.errors import NotPermitted

HIVE, SWARM = "probe-hive", "probe"
HUB: Any = object()


def _owned(redis: Any) -> set[str]:
    if redis is not HUB:
        raise NotPermitted("a member login reads no login record")
    return {HIVE, "probe-silent"}


def learned() -> bool:
    bus: Any = Mock()
    admitter: Any = SimpleNamespace(store=SimpleNamespace(redis=HUB))

    def request(subject: str, data: bytes, timeout_ms: int) -> bytes:
        return slots.handle(bus, subject, data, lambda: 0, admitter)

    bus.request.side_effect = request
    member = SimpleNamespace(redis=object(), slugs=list[str])
    beating = [{"id": HIVE}, {"id": "probe-silent"}]
    with ExitStack() as stack:
        for context in (
            patch.object(login, "logins", return_value={1: "probe-free", 2: "probe-held"}),
            patch.object(holders, "_local", return_value=({2: "probe master"}, {})),
            patch.object(holders.swarm_store, "connect", return_value=member),
            patch.object(holders.agent_lists, "processes", return_value=({}, True)),
            patch.object(registry, "live", return_value=True),
            patch.object(machine, "owned", side_effect=_owned),
            patch.object(machine, "removed", return_value={}),
            patch.object(scope, "member", return_value=HIVE),
            patch.object(BusConfig, "from_environ", return_value=BusConfig(backend="nats")),
            patch("scripts.events.factory.open_bus", return_value=bus),
            patch.dict("os.environ", {"AGENTIHOOKS_BUS_SWARMS": SWARM}),
        ):
            stack.enter_context(context)
        hives = stack.enter_context(patch.object(registry, "hives", return_value=beating))
        if holders.snapshot().protected != {2: "probe master"}:
            return False
        hives.return_value = beating[:1]
        if set(holders.snapshot().protected) != {1, 2}:
            return False
        hives.return_value = beating
        bus.request.side_effect = TimeoutError
        return set(holders.snapshot().protected) == {1, 2}


check = learned
