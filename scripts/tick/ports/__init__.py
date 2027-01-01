from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.tick.ports.contracts import (
        Coordination,
        Host,
        Inbox,
        Ledger,
        Llm,
        Metrics,
        Processes,
        Runtime,
        SourceControl,
        UndeclaredEffect,
        Unsupported,
    )
    from scripts.tick.ports.tools import Tools

__all__ = [
    "Coordination",
    "Host",
    "Inbox",
    "Ledger",
    "Llm",
    "Metrics",
    "Processes",
    "Runtime",
    "SourceControl",
    "Tools",
    "UndeclaredEffect",
    "Unsupported",
]


def __getattr__(name: str) -> Any:
    """Load a port's contract with its first use, since each hook loads this package for the records alone."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "Tools":
        from scripts.tick.ports import tools as module
    else:
        from scripts.tick.ports import contracts as module
    found = getattr(module, name)
    globals()[name] = found
    return found
