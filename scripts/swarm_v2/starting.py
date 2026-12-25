"""The control API of a controller replica that leads but does not serve yet: the live probe answered without the store,
every other request refused, since the recorded leader may be this replica."""

from typing import Any

from scripts.swarm_v2.api import health
from scripts.swarm_v2.auth_context import GrantRefused
from scripts.swarm_v2.standby import NO_LEADER, UNAVAILABLE

STARTING = "starting"


def route(method: str, path: str, authorization: str, body: object) -> tuple[int, dict[str, Any]]:
    """Answer one request that reaches the API port before the control service takes it."""
    if (method, path) == ("GET", health.LIVE_PATH):
        return 200, {"probe": health.SHALLOW, "status": STARTING}
    return 503, GrantRefused(UNAVAILABLE, NO_LEADER).detail()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
