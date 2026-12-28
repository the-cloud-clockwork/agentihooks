"""What a keeper that acts asks of the servers and where it publishes, for the streams it keeps. The login of a live
keeper holds exactly this: the play repairs with a login that holds no more."""

from collections.abc import Mapping, Sequence

ASKS = ("INFO", "MSG.GET", "PEER.REMOVE", "UPDATE", "LEADER.STEPDOWN", "PURGE")
HEARS = "_INBOX.>"


def publishes(streams: Mapping[str, Sequence[str]]) -> list[str]:
    asked = [f"$JS.API.STREAM.{ask}.{name}" for name in sorted(streams) for ask in ASKS]
    return asked + sorted({subject for subjects in streams.values() for subject in subjects})
