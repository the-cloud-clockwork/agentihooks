"""What a keeper that acts asks of the servers and where it publishes, for the streams it keeps: its own asks, what
the reader that lists a stream publishes to be made, to tell how far it came and to answer the servers' flow control,
and the streams' subjects. The login of a live keeper holds exactly this: the play repairs with a login that holds no
more."""

from collections.abc import Mapping, Sequence

ASKS = ("INFO", "MSG.GET", "PEER.REMOVE", "UPDATE", "LEADER.STEPDOWN", "PURGE")
READS = ("$JS.API.CONSUMER.CREATE.{}", "$JS.API.CONSUMER.INFO.{}.*", "$JS.FC.{}.*.*")


OWN = "$SYS.REQ.USER.INFO"


def publishes(streams: Mapping[str, Sequence[str]]) -> list[str]:
    asked = [
        one
        for name in sorted(streams)
        for one in (*(f"$JS.API.STREAM.{ask}.{name}" for ask in ASKS), *(read.format(name) for read in READS))
    ]
    return [*asked, *sorted({subject for subjects in streams.values() for subject in subjects}), OWN]


def covers(right: str, subject: str) -> bool:
    """Whether a right lets a login publish on every subject the given one names: word for word, a star for one
    word, a tail for one word or more."""
    held, wanted = right.split("."), subject.split(".")
    for at, word in enumerate(held):
        if word == ">":
            return len(wanted) > at
        if at >= len(wanted) or wanted[at] == ">" or word not in ("*", wanted[at]):
            return False
    return len(held) == len(wanted)


def lacking(allowed: Sequence[str], streams: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """For each stream, the subjects a repair of it publishes on that no right of the login covers; a stream the
    login may repair is left out. The ask for the rights themselves is no part of a repair."""
    short = dict[str, list[str]]()
    for name in sorted(streams):
        needs = [one for one in publishes({name: streams[name]}) if one != OWN]
        lacks = [one for one in needs if not any(covers(right, one) for right in allowed)]
        if lacks:
            short[name] = lacks
    return short
