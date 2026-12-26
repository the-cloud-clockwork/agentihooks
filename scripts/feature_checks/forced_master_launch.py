"""Live check that a forced launch of the front door master, asked by a revive or by the night watch, is handed to the
detached launch of the tick master step and nothing is launched in the asking thread, asked of the installed code
over a stand in store."""

from collections.abc import Callable
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

SLUG = "probe"
NOW = 1_800_000_000_000
DISPATCHED = "started detached master launch 4321"
Ask = Callable[[Any, Any, Any], list[str]]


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


def _handed(ask: Ask) -> bool:
    """Whether ``ask`` hands its launch to the detached launch once, with the force, and launches nothing itself."""
    from scripts.swarm import master_tick_launch, tick

    config: Any = SimpleNamespace(state="running")
    store: Any = MagicMock(redis=dict[str, str]())
    store.agents.return_value = []
    store.config.return_value = config
    runtime: Any = MagicMock()
    runtime.live_names.return_value = set[str]()
    with (
        patch.object(master_tick_launch, "start", return_value=[DISPATCHED]) as dispatch,
        patch.object(tick, "_recover_master", return_value=[]),
        patch.object(tick, "_master", return_value=["launched in the asking thread"]) as inline,
    ):
        actions = ask(store, config, runtime)
    return (
        actions == [DISPATCHED]
        and dispatch.call_count == 1
        and dispatch.call_args.kwargs == {"forced": True}
        and not inline.called
    )


def detached() -> bool:
    """Whether a revive of the front door and the respawn of the night watch each hand their forced launch to the
    detached launch and launch nothing themselves."""
    return _handed(_revive) and _handed(_night_watch)
