"""Whether a pod of a hive leaves a launch to a sibling pod that can take it."""

from typing import TYPE_CHECKING, Any

from scripts.hive import admission, headroom, placement, pod_identity, pod_owner, registry
from scripts.swarm.store import MASTER

if TYPE_CHECKING:
    from scripts.hive.orders import Start


def sibling_takes(redis: Any, hive: str, order: "Start") -> bool:
    """Whether this pod holds no login for a master start, or has no room for a worker, and a live sibling pod that takes
    agents has it. False while the pod identity switch is off and for a launch no pod can take."""
    siblings, own = pod_owner.siblings(redis, hive), pod_identity.name()
    if not siblings:
        return False
    record: dict[str, Any] = registry.show(redis, hive) or {}
    members: dict[str, dict[str, Any]] = record.get("members", {})
    siblings = {pod for pod in siblings if members.get(pod, {}).get("draining") != placement.YES}
    if order.lane != MASTER:
        return _room(redis, hive, own) == 0 and any(_room(redis, hive, pod) for pod in siblings)
    key = placement.account_key(order.slot)
    rows: list[dict[str, Any]] = record.get("master_logins", [])
    holding = {row.get(pod_identity.FIELD) for row in rows if placement.account_key(row["account"]) == key}
    return order.route_kind == placement.MASTER_LOGIN and own not in holding and bool(holding & siblings)


def _room(redis: Any, hive: str, pod: str) -> int | None:
    """The launches a pod's own fresh headroom reading leaves room for, None without one."""
    reading = headroom.of_pod(redis, hive, pod, registry.wall_ms())
    return admission.room(reading).room if reading else None
