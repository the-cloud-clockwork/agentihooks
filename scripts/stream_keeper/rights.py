"""What a keeper that acts asks of the servers and where it publishes, for the streams it keeps: its own asks, what
the reader that lists a stream publishes to be made, to tell how far it came and to answer the servers' flow control,
the streams' subjects and the ask for the rights of its own login. The login of a live keeper holds exactly this: the
play repairs with a login that holds no more. What a login lacks of it is read from the rights the server names."""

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


def meets(right: str, subject: str) -> bool:
    """Whether a right and a subject name one subject in common, so that a login denied the right may not publish
    on all the subject names."""
    held, wanted = right.split("."), subject.split(".")
    for word, other in zip(held, wanted, strict=False):
        if ">" in (word, other):
            return True
        if "*" not in (word, other) and word != other:
            return False
    return len(held) == len(wanted)


def lacking(
    allowed: Sequence[str], streams: Mapping[str, Sequence[str]], denied: Sequence[str] = ()
) -> dict[str, list[str]]:
    """For each stream, the subjects a repair of it publishes on that no right of the login covers or that a right
    it is denied meets; a stream the login may repair is left out. The ask for the rights themselves is no part of
    a repair."""
    short = dict[str, list[str]]()
    for name in sorted(streams):
        needs = [one for one in publishes({name: streams[name]}) if one != OWN]
        lacks = [
            one
            for one in needs
            if not any(covers(right, one) for right in allowed) or any(meets(right, one) for right in denied)
        ]
        if lacks:
            short[name] = lacks
    return short
