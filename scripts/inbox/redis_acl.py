"""The Redis users hive members had, for the move of the keys, the only code left that asks a Redis for them."""

from collections.abc import Callable
from typing import Any

from scripts.swarm.keyspace import ROOT

# A Redis started without --aclfile keeps users in memory only; there is nothing to save.
NO_ACL_FILE = "not configured to use an ACL file"
LEFT = f"{ROOT}-hive:redis-users-left"


class Refused(Exception):
    pass


def _call[T](action: Callable[[], T]) -> T:
    from scripts.storage.errors import StoreError

    try:
        return action()
    except StoreError as exc:
        raise Refused(str(exc)) from exc


def regrant(client, user: str, categories, keys, channels) -> None:
    _call(
        lambda: client.acl_setuser(
            user,
            enabled=True,
            reset_keys=True,
            reset_channels=True,
            categories=categories,
            keys=keys,
            channels=channels,
        )
    )


def own_keys(client: Any) -> list[str]:
    """The key patterns of the user client is logged in as."""
    held: dict[str, Any] | None = _call(lambda: client.acl_getuser(client.acl_whoami()))
    return [*held["keys"]] if held else []


def drop(client: Any, user: str) -> bool:
    """Whether a Redis answered, so that it does not have the user any more."""
    return _call(lambda: client.acl_deluser(user)) is not None


def end(client: Any, *users: str) -> None:
    """Drop users for good, with those left from before. While no Redis answers it may still have them, so their names
    are kept with the swarm's keys until a later call reaches it."""
    held = set(map(str, _call(lambda: client.smembers(LEFT))))
    ended = sorted({*users, *held})
    if not ended:
        return
    if all([drop(client, user) for user in ended]) and save(client):
        if held:
            _call(lambda: client.srem(LEFT, *held))
    else:
        _call(lambda: client.sadd(LEFT, *ended))


def save(client: Any) -> bool:
    """Whether a Redis answered; one without an ACL file has nothing to save."""
    from scripts.storage.errors import StoreRefused

    try:
        return _call(client.acl_save) is not None
    except Refused as exc:
        if not isinstance(exc.__cause__, StoreRefused) or NO_ACL_FILE not in str(exc):
            raise
        return True
