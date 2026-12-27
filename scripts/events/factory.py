from collections.abc import Callable, Mapping
from typing import cast

from .bus import Bus
from .config import BusConfig

Opener = Callable[[BusConfig], Bus]


def _memory(config: BusConfig) -> Bus:
    from .memory import open_bus

    return cast(Bus, open_bus(config))


def _nats(config: BusConfig) -> Bus:
    from .nats import open_bus

    return cast(Bus, open_bus(config))


BACKENDS: dict[str, Opener] = {"memory": _memory, "nats": _nats}


def open_bus(config: BusConfig, registry: Mapping[str, Opener] = BACKENDS) -> Bus:
    opener = registry.get(config.backend)
    if opener is None:
        raise ValueError(f"unknown bus backend {config.backend!r}; known: {', '.join(sorted(registry))}")
    return opener(config)
