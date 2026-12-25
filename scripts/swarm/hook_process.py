"""Whether this process is a hook, which lives for a fraction of a second; hooks.hook_manager says so as it starts."""

from typing import Any

active = False


def lacking(error: ImportError) -> Exception:
    """The refusal of a host without the packages NATS needs, the same as of one that cannot reach it."""
    from scripts.storage.errors import StoreGone

    return StoreGone(f"the swarm's keys are in NATS and this host lacks a package for it: {error}")


def follow(client: Any) -> Any:
    """client, or one that follows the swarm's keys to NATS with the short limits of a hook. A host without the packages
    NATS needs is refused as one that cannot reach it, because every hook already goes on after that."""
    try:
        from scripts.inbox import hook_records
    except ImportError as error:
        raise lacking(error) from error
    return hook_records.follow(client)
