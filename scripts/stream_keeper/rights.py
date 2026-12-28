"""What a keeper that acts asks of the servers and where it publishes, for the streams it keeps: its own asks, what
the reader that lists a stream publishes to be made, to tell how far it came and to answer the servers' flow control,
and the streams' subjects. The login of a live keeper holds exactly this: the play repairs with a login that holds no
more."""

from collections.abc import Mapping, Sequence

ASKS = ("INFO", "MSG.GET", "PEER.REMOVE", "UPDATE", "LEADER.STEPDOWN", "PURGE")
READS = ("$JS.API.CONSUMER.CREATE.{}", "$JS.API.CONSUMER.INFO.{}.*", "$JS.FC.{}.*.*")


def publishes(streams: Mapping[str, Sequence[str]]) -> list[str]:
    asked = [
        one
        for name in sorted(streams)
        for one in (*(f"$JS.API.STREAM.{ask}.{name}" for ask in ASKS), *(read.format(name) for read in READS))
    ]
    return asked + sorted({subject for subjects in streams.values() for subject in subjects})
