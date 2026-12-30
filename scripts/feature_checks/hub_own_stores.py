"""Live check that a login signed with the installed controller claims may write every state store the hub opens when it
starts its reactors, and that no hive member login may write the store of the outage watch."""

from collections.abc import Iterable
from typing import Any, cast


def _opened() -> set[str]:
    """The stores the installed hub opens on a bus in memory."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.hub import registry, runner

    bus: Any = open_bus(BusConfig())
    opened, state = set[str](), bus.state

    def recorded(bucket: str) -> Any:
        opened.add(bucket)
        return state(bucket)

    bus.state = recorded
    try:
        runner.HubRunner(bus, registry.configured(bus), "probe")
    finally:
        bus.close()
    return opened


def _writes(claims: dict[str, Any], stores: Iterable[str]) -> list[bool]:
    from scripts.events import nats_names, nkey

    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    login = nkey.encode_jwt(account, user.public, "probe", claims)
    return [nats_names.permits(login, f"$KV.{store}.probe") for store in stores]


def writable_by_the_hub_alone() -> bool:
    from scripts.hive import nats_grant
    from scripts.hub import outages

    opened = _opened()
    members = (
        nats_grant.member_claims("UPROBE"),
        nats_grant.member_claims("UPROBE", ("probe",), member="probe", master=True, state_admin=True),
    )
    return (
        outages.BUCKET in opened
        and all(_writes(cast(Any, nats_grant).controller_claims(), opened))
        and not any(_writes(claims, [outages.BUCKET])[0] for claims in members)
    )
