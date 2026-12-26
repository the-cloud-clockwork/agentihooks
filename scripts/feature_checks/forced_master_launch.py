"""Live check that a forced launch of the front door master, asked by a revive or by the night watch, is handed to the
detached child of the tick master launch and nothing is launched in the asking thread, asked of the installed code
over a stand in store."""

import json
import tempfile
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
NOW = 1_800_000_000_000
PID = 4321
Ask = Callable[[Any, Any, Any], list[str]]


class _Keys(dict[str, Any]):
    """The keys of one swarm with the one write a dispatch makes: set if absent."""

    def set(self, key: str, value: str, nx: bool = False, px: int = 0) -> bool:
        if nx and key in self:
            return False
        self[key] = value
        return True


def _key(*parts: str) -> str:
    return ":".join(parts)


def _kept(name: str) -> None:
    return None


def _respawn(watch: Any) -> Any:
    return watch.respawn()


def _revive(store: Any, config: Any, runtime: Any) -> list[str]:
    from scripts.tick.steps import masters as master_steps

    return cast(Any, master_steps)._respawn_front(SLUG, config, store, runtime, NOW, _kept, True)


def _night_watch(store: Any, config: Any, runtime: Any) -> list[str]:
    from scripts.swarm import tick
    from scripts.swarm.health import night_watch
    from scripts.tick.steps import masters as master_steps

    with (
        patch.object(night_watch, "run", _respawn),
        patch.object(night_watch, "authorized", return_value=True),
        patch.object(night_watch.tick_master, "finish_dead_starting", return_value=[]),
        patch.object(tick, "PLACING", nullcontext()),
    ):
        return cast(Any, master_steps)._night_watch(SLUG, store, MagicMock(), runtime, {}, NOW, False)


def _dispatched(ask: Ask) -> bool:
    """Whether ``ask`` starts the detached child once, reserves its force and the asking deployment, and launches
    nothing in its own thread."""
    from scripts.swarm import lease, master_tick_launch, tick

    config: Any = SimpleNamespace(state="running")
    store: Any = MagicMock(redis=_Keys())
    store.key.side_effect = _key
    store.agents.return_value = []
    store.config.return_value = config
    runtime: Any = MagicMock(held=lease.Lease("probe-host", 1, NOW), deployment="local")
    runtime.live_names.return_value = set[str]()
    child = MagicMock(return_value=SimpleNamespace(pid=PID))
    process = SimpleNamespace(
        Popen=child, DEVNULL=master_tick_launch.subprocess.DEVNULL, STDOUT=master_tick_launch.subprocess.STDOUT
    )
    with (
        tempfile.TemporaryDirectory() as home,
        patch.object(master_tick_launch, "SWARM_HOME", Path(home)),
        patch.object(master_tick_launch, "subprocess", process),
        patch.object(master_tick_launch.master_fallback, "launch_env", return_value={}),
        patch.object(tick, "_recover_master", return_value=[]),
        patch.object(tick, "_master", return_value=["launched in the asking thread"]) as inline,
    ):
        actions = ask(store, config, runtime)
    kept: dict[str, Any] = json.loads(store.redis.get(master_tick_launch.key(store, SLUG)) or "{}")
    return (
        actions == [f"started detached master launch {PID}"]
        and child.call_count == 1
        and not inline.called
        and kept.get("forced") is True
        and kept.get("deployment") == "local"
    )


def detached() -> bool:
    """Whether a revive of the front door and the respawn of the night watch each hand their forced launch to the
    detached child and launch nothing themselves."""
    return _dispatched(_revive) and _dispatched(_night_watch)
