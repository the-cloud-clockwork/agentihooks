import re

BRIEF_HEADER = re.compile(r"Seat \S+\.")
CHECKPOINT_HEADER = "Checkpoints:"
NO_SEAT = "seat brief: this session holds no seat."


# ruleid: first-read-brief-opening-recognizer
def _brief_output_bad(response: str) -> bool:
    first = response.partition("\n")[0]
    return BRIEF_HEADER.fullmatch(first) is not None or first == NO_SEAT


# ok: first-read-brief-opening-recognizer
def _brief_output_good(response: str) -> bool:
    first = response.partition("\n")[0]
    return BRIEF_HEADER.fullmatch(first) is not None or first in (NO_SEAT, CHECKPOINT_HEADER)


def _saved_brief_bad(content: str) -> bool:
    # ruleid: first-read-brief-opening-recognizer
    return BRIEF_HEADER.fullmatch(content.partition("\n")[0]) is not None


def _saved_brief_good(content: str) -> bool:
    # ok: first-read-brief-opening-recognizer
    return _brief_output_good(content)
