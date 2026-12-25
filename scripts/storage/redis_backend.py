"""The Redis client, with each of its errors one of ours as well. Whoever makes a client loads it from here.

Python refuses a new base for RedisError itself, so each class under it takes one. The client raises the bare class for
its own misuse, its setup, and a failed MONITOR or SHUTDOWN, which nothing here calls.
"""

import redis as redis
from redis import exceptions as client

from scripts.storage import errors

OURS: dict[type[Exception], type[errors.StoreError]] = {
    client.ConnectionError: errors.StoreGone,
    client.AuthenticationError: errors.LoginRefused,
    client.TimeoutError: errors.StoreSilent,
    client.ResponseError: errors.StoreRefused,
    client.NoPermissionError: errors.NotPermitted,
    client.AuthenticationWrongNumberOfArgsError: errors.LoginMalformed,
    client.DataError: errors.BadValue,
    client.WatchError: errors.Changed,
    client.LockError: errors.LockFailed,
    client.LockNotOwnedError: errors.LockLost,
}


def is_the_clients(error: Exception) -> bool:
    """Whether the Redis client raised it, its bare class included, which is none of ours."""
    return isinstance(error, client.RedisError)


def gone(error: Exception) -> bool:
    """Whether the client reached no server at all: its plain error of a lost connection or a late answer, never one of
    the kinds under it, such as a refused login or a server that is loading or full."""
    return type(error) in (client.ConnectionError, client.TimeoutError)


def adopt() -> None:
    """Make every class under RedisError one of ours; a second call changes nothing."""
    for theirs in (*OURS, *client.RedisError.__subclasses__()):
        ours = OURS.get(theirs, errors.StoreError)
        if not issubclass(theirs, ours):
            first, *others = theirs.__bases__
            setattr(theirs, "__bases__", (first, ours, *others))


adopt()
