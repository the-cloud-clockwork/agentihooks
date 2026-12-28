"""Live check that a tick pass whose store read fails right after it took the tick lock leaves the lock free for the
next pass, asked of the installed controller over a store held in memory."""

import json
from contextlib import nullcontext, redirect_stderr
from io import StringIO
from typing import Any
from unittest.mock import Mock, patch

SLUG, LOCK_MS = "probe", 60_000
LOCK = f"{SLUG}:tick-lock"


def freed() -> bool:
    """Whether the failed pass leaves no lock, the next pass of this process begins and gives its lock back, and a
    pass leaves the lock of another holder."""
    from scripts.hub import owned_leases
    from scripts.storage.errors import StoreGone
    from scripts.swarm import controller, lease

    kept: dict[str, str] = {}

    def named(*parts: str) -> str:
        return ":".join(parts)

    def keep(key: str, value: str, px: int) -> None:
        kept[key] = value

    def read(_key: str) -> int:
        if LOCK in kept:
            raise StoreGone(SLUG)
        return 0

    redis = Mock(get=kept.get, set=keep, delete=kept.pop, exists=read)
    redis.pipeline.side_effect = lambda: nullcontext(redis)
    store: Any = Mock(redis=redis, key=named)
    with (
        patch.object(lease, "acquire", return_value=lease.Lease(SLUG, 1, 0)),
        patch.object(lease, "require"),
        patch.object(owned_leases, "start"),
        redirect_stderr(StringIO()),
    ):
        try:
            controller.begin_pass(store, SLUG, LOCK_MS)
            return False
        except StoreGone:
            left = dict(kept)
        redis.exists = Mock(return_value=0)
        begun = controller.begin_pass(store, SLUG, LOCK_MS)
        if left or isinstance(begun, str):
            return False
        controller.release_tick_lock(store, SLUG, begun[1])
        given_back = not kept
        other = {LOCK: json.dumps({"epoch": 1, "token": "other"})}
        kept.update(other)
        return given_back and isinstance(controller.begin_pass(store, SLUG, LOCK_MS), str) and kept == other
