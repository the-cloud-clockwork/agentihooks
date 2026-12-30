import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

from scripts.events import factory, memory, scheduler_state, state
from scripts.events.bus import Bus, StateStore
from scripts.events.config import BACKEND_ENV, ROOT_BUS_FILE, URL_ENV, BusConfig
from scripts.storage.errors import StoreError
from scripts.swarm import naming

BUCKETS = (*state.FLEET_BUCKETS, "fencing", "counters", "work", "scheduler")
URL = "nats://root.invalid:4222"


def _open(bucket: str) -> StateStore:
    if bucket == "scheduler":
        return scheduler_state.open_scheduler_state(bucket)
    return state.for_store(SimpleNamespace(redis=None), bucket)


def shared() -> bool:
    root = memory.open_bus(BusConfig())
    opened: list[BusConfig] = []
    private: list[memory.MemoryBus] = []
    bus = Mock()

    def stored(bucket: str, **kwargs: object) -> StateStore:
        return root.state(bucket)

    bus.state.side_effect = stored

    def connect(config: BusConfig) -> Bus | memory.MemoryBus:
        opened.append(config)
        if config.backend == "nats" and config.url == URL:
            return cast(Bus, bus)
        held = memory.open_bus(config)
        private.append(held)
        return held

    key = naming.build("engineer", "abcdef", 1).replace("@", "-")
    try:
        with TemporaryDirectory() as folder:
            saved = Path(folder) / ROOT_BUS_FILE
            saved.parent.mkdir(parents=True)
            saved.write_text(f"{BACKEND_ENV}=nats\n{URL_ENV}={URL}\n")
            environ = {
                "HOME": folder,
                "AGENTIHOOKS_HOME": folder,
                state.BACKEND_ENV: "bus",
                state.BUS_BUCKETS_ENV: ",".join(state.FLEET_BUCKETS),
            }
            with (
                patch.dict(os.environ, environ, clear=True),
                patch.object(factory, "open_bus", connect),
                patch.object(
                    state, "_root", lru_cache(cast(Callable[[BusConfig], Bus], getattr(state, "_root").__wrapped__))
                ),
                patch.object(
                    scheduler_state,
                    "_bus",
                    lru_cache(cast(Callable[[BusConfig], Bus], getattr(scheduler_state, "_bus").__wrapped__)),
                ),
                patch("atexit.register"),
            ):
                for bucket in BUCKETS:
                    _open(bucket).create(key, b"shared")
                    row = root.state(bucket).get(key)
                    if row is None or row.value != b"shared":
                        return False
        return bool(opened) and all(config.backend == "nats" and config.url == URL for config in opened)
    except StoreError:
        return False
    finally:
        for held in private:
            held.close()
        root.close()
