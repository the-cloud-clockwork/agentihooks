"""Read the time limit out of what the operator typed: a duration counted from now or a clock time, in English or
Spanish, with his typos. Pasted blocks are not his words and are left out. A reminder of a limit he gave ("I gave an
hour") is read as that duration from now, which is a guess; a false catch is dropped by hand. A time that only describes how
a thing behaves ("it goes to the archive in 8 hours") sets no limit."""

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

OPEN = "<pasted_content"
CLOSE = "</pasted_content"
EDGES = ".,;:!?¡¿()[]{}\"'*_-"
FIGURES = "0123456789.,:"
PAD = 8
NUMBERS = {
    "a": 1.0,
    "an": 1.0,
    "one": 1.0,
    "un": 1.0,
    "una": 1.0,
    "half": 0.5,
    "media": 0.5,
    "two": 2.0,
    "dos": 2.0,
    "three": 3.0,
    "tres": 3.0,
}
UNITS = {"min": 1, "mins": 1, "hr": 60, "hrs": 60}
ATTACHED = {"m": 1, "h": 60}
STEMS = (("minut", 1), ("hour", 60), ("hora", 60))
SINGULAR = frozenset({"minute", "minuto", "hour", "hora"})
NEXT = frozenset({"next", "proxima", "proximas", "proximo", "proximos"})
WITHIN = frozenset({"in", "en", "within", "dentro"})
HAVE = frozenset({"have", "tienes", "tienen", "tiene", "teneis"})
GAVE = frozenset({"di", "doy", "dado"})
GAVE_STEMS = ("gav", "giv")
CAPS = frozenset({"limit", "limite", "max", "maximo", "maximum"})
ARTICLES = (
    frozenset({"the", "following", "la", "las", "los", "el", "de", "less", "than", "under", "about", "menos", "just"})
    | NEXT
)
BLOCKED = frozenset({"past", "last", "ago", "every", "few", "had", "been", "spent", "wasted", "lost", "waited"})
BY = frozenset({"by", "before", "until", "till", "til"})
SPANISH = frozenset({"antes", "para", "hasta", "a"})
FRONT = frozenset({"for", "by", "before", "until", "para"})
TOMORROW = frozenset({"tmrw", "tmr", "manana"})
TOMORROW_STEMS = ("tomor", "tomm")
MERIDIEMS = {"am": 0, "pm": 12}
QUOTES = "\"'“”‘’"
HURRY = ("hurr", "hury")
YOURS = frozenset({"tienes", "teneis"})
ADDRESSED = frozenset({"you", "u", "we", "i", "ya", "your", "my", "agents", "builders", "masters"})
FILLERS = frozenset(
    {"ok", "okay", "please", "now", "all", "just", "mate", "man", "max", "and", "yes", "no", "then", "so", "ya", "done"}
)
CONDITIONS = frozenset({"if", "when", "whenever", "unless", "si", "cuando"})
WISHED = frozenset({"want", "need", "quiero", "necesito"})
DONE_TO = frozenset({"do", "get", "make", "haz"})
OBJECTS = frozenset({"it", "this", "that", "them", "all", "everything", "now", "todo", "esto", "eso"})
COMPLAINED = frozenset({"havent", "haven't", "ehavent", "hasnt", "hasn't", "didnt", "didn't"})
PEOPLE = frozenset({"you", "u", "we"})
DUTY = frozenset({"must", "needs", "gotta"})
OWED = frozenset({"has", "have", "are", "is"})
DENIED = frozenset({"no", "not", "dont", "don't"})
TOLD = frozenset({"have", "can", "how", "was", "were", "resets"})
FINISHED = (
    *("deliver", "ship", "finis", "finsh", "fnish", "done", "fix", "build", "built", "buid", "land", "releas", "clos"),
    *("merg", "complet", "compelt", "accompl", "ready", "strok", "strik", "push", "deploy", "solv"),
    *("termin", "acab", "entreg", "arregl", "list", "hech"),
)
DESCRIBED = frozenset({"will", "goes", "go", "gets", "is", "are", "has", "se"})
PRESSED = frozenset({"must", "you", "u", "needs", "lets", "let's"})
CLOSE_BY = 5
NEAR = 12


@dataclass(frozen=True)
class Limit:
    """The moment a typed limit ends, in UTC, and the words that set it as he typed them."""

    at: datetime
    phrase: str


@dataclass(frozen=True)
class Clock:
    """A written clock time: its hour and minute, the twelve hours its am or pm adds, whether it is marked as a time
    by a colon, am or pm, whether UTC is named, and the index after it."""

    hour: int
    minute: int
    half: int | None
    explicit: bool
    utc: bool
    end: int


def typed_only(words: str) -> str:
    """His words without the pasted blocks; a block that never closes is left out to the end."""
    kept: list[str] = []
    rest = words
    while rest:
        before, opened, after = rest.partition(OPEN)
        kept.append(before)
        name, _, body = after.partition(">")
        rest = body.partition(f"{CLOSE}{name}>")[2] if opened else ""
    return "\n".join(kept)


def plain(token: str) -> str:
    """A typed word in lower case, without accents and without the punctuation around it."""
    folded = unicodedata.normalize("NFKD", token.lower())
    return "".join(char for char in folded if not unicodedata.combining(char)).strip(EDGES)


def split(token: str) -> tuple[str, str]:
    """A word's leading figures and the letters after them."""
    cut = 0
    while cut < len(token) and token[cut] in FIGURES:
        cut += 1
    return token[:cut], token[cut:]


def number(token: str) -> float | None:
    """The amount a figure or a number word names, None for any other word."""
    if token in NUMBERS:
        return NUMBERS[token]
    figure = token.replace(",", ".", 1)
    return float(figure) if figure.replace(".", "", 1).isdigit() and figure.isascii() else None


def unit(token: str) -> int:
    """The minutes in one of the unit a word names, 0 for any other word."""
    return UNITS.get(token) or next((size for stem, size in STEMS if token.startswith(stem)), 0)


def gave(token: str) -> bool:
    """Whether the word says that he gave the time, typos of gave and give included."""
    return token in GAVE or token.startswith(GAVE_STEMS)


def tomorrow(token: str) -> bool:
    """Whether the word names the next day."""
    return token in TOMORROW or token.startswith(TOMORROW_STEMS)


def duration(tokens: list[str], start: int) -> tuple[float, int] | None:
    """The minutes of the duration that starts at this word and the index after it. One word may stand between the
    amount and its unit; a unit without an amount counts once, and only in the singular."""
    figures, letters = split(tokens[start])
    if figures and letters:
        amount, size = number(figures), ATTACHED.get(letters) or unit(letters)
        return (amount * size, start + 1) if amount is not None and size else None
    amount = number(tokens[start])
    if amount is None:
        return (float(unit(tokens[start])), start + 1) if tokens[start] in SINGULAR else None
    if size := unit(tokens[start + 1]):
        return amount * size, start + 2
    size = unit(tokens[start + 2])
    return (amount * size, start + 3) if size and tokens[start + 1] not in BLOCKED else None


def reach(token: str) -> tuple[int, frozenset[str] | None] | None:
    """How many words may stand between a lead word and its duration and which words those may be, None for a word
    that leads no duration; no set means any word that does not speak of the past."""
    if token in NEXT:
        return 0, ARTICLES
    if token in WITHIN:
        return 3, ARTICLES
    return (2, None) if token in HAVE or gave(token) or token.startswith(HURRY) else None


def led(tokens: list[str], at: int) -> tuple[float, int] | None:
    """The duration the lead word at this index opens: in, within, next, hurry, you have, I gave, also in Spanish."""
    found = reach(tokens[at])
    if found is None:
        return None
    most, allowed = found
    for start in range(at + 1, at + 2 + most):
        if lasting := duration(tokens, start):
            return lasting
        if tokens[start] in BLOCKED or (allowed is not None and tokens[start] not in allowed):
            return None
    return None


def trailed(tokens: list[str], at: int) -> tuple[float, int] | None:
    """The duration at this index that one of the next three words names as a limit or as time he gave."""
    found = duration(tokens, at)
    if found is None:
        return None
    for index in range(found[1], found[1] + 3):
        if gave(tokens[index]) or tokens[index] in CAPS:
            return found[0], index + 1
    return None


def clock(tokens: list[str], start: int) -> Clock | None:
    """The clock time written at this index with the am, pm and UTC that follow it, None for anything else."""
    figures, letters = split(tokens[start].replace(".", ""))
    hours, _, minutes = figures.partition(":")
    if not hours.isdigit() or (minutes and not minutes.isdigit()) or letters not in ("", *MERIDIEMS):
        return None
    half, end = MERIDIEMS.get(letters), start + 1
    following = tokens[end].replace(".", "")
    if half is None and following in MERIDIEMS:
        half, end = MERIDIEMS[following], end + 1
    hour, minute = int(hours), int(minutes or 0)
    if minute > 59 or hour > (12 if half is not None else 23) or (half is not None and hour == 0):
        return None
    utc = tokens[end] == "utc"
    return Clock(hour, minute, half, bool(minutes) or half is not None, utc, end + utc)


def moment(found: Clock, next_day: bool, now: datetime) -> datetime:
    """When the clock time comes: on the next day when tomorrow is named, else the next time after now; an hour up
    to twelve with no am or pm is taken as the nearer of its two readings."""
    local = now.astimezone(UTC) if found.utc else now
    if found.half is not None:
        hours = [found.hour % 12 + found.half]
    elif next_day or found.hour > 12 or found.hour == 0:
        hours = [found.hour]
    else:
        hours = [found.hour % 12, found.hour % 12 + 12]
    day = local + timedelta(days=1) if next_day else local
    times = [day.replace(hour=hour, minute=found.minute, second=0, microsecond=0) for hour in hours]
    return times[0] if next_day else min(time if time > local else time + timedelta(days=1) for time in times)


def by_clock(tokens: list[str], at: int, now: datetime) -> tuple[datetime, int, int] | None:
    """The clock limit that starts at this index, with the indexes of its first word and after its last: by, before
    and until need a time marked by a colon, am or pm; tomorrow at and the Spanish a las take a bare hour."""
    next_day = tomorrow(tokens[at])
    index = at + next_day
    start = at - 1 if next_day and at and tokens[at - 1] in FRONT else at
    strong = False
    article = index + (tokens[index] in SPANISH) + (tokens[index + 1] == "de")
    if tokens[index] in SPANISH and tokens[article] in ("las", "la"):
        index, strong = article + 1, True
    elif tokens[index] in BY or (next_day and tokens[index] == "at"):
        index, strong = index + 1, tokens[index] == "at"
    elif not next_day:
        return None
    found = clock(tokens, index)
    if found is None or not (strong or found.explicit):
        return None
    named = next_day or any(tomorrow(token) for token in (*tokens[max(at - 3, 0) : at], tokens[found.end]))
    end = found.end + (not next_day and tomorrow(tokens[found.end]))
    return moment(found, named, now), start, end


def by_duration(tokens: list[str], at: int, now: datetime) -> tuple[datetime, int, int] | None:
    """The duration limit that starts at this index, counted from now, with its first index and the one after it."""
    found = led(tokens, at) or trailed(tokens, at)
    return (now + timedelta(minutes=found[0]), at, found[1]) if found else None


def sentences(text: str) -> list[list[str]]:
    """His words as he typed them, sentence by sentence; a line break ends one too."""
    found: list[list[str]] = []
    for line in text.splitlines():
        found.append([])
        for word in line.split():
            found[-1].append(word)
            if word.endswith((".", "!", "?", ";")) and plain(word).replace(".", "") not in MERIDIEMS:
                found.append([])
    return [sentence for sentence in found if sentence]


def quoted(typed: list[str], start: int, end: int) -> bool:
    """Whether the words from start to end stand in quotation marks of their own: then he speaks of them."""
    return typed[start][0] in QUOTES and typed[end - 1].rstrip(".,;:!?")[-1:] in tuple(QUOTES)


def strong(tokens: list[str], start: int, end: int) -> bool:
    """Whether the words of a duration alone make it a limit: next, hurry, time he gave, or time that he, you, we or
    his agents have."""
    leads = tokens[start:end]
    if any(token in NEXT or gave(token) for token in leads):
        return True
    if any(token.startswith(HURRY) for token in leads):
        return not start or tokens[start - 1] not in DENIED
    if tokens[start] not in HAVE or WITHIN.intersection(leads):
        return False
    return tokens[start] in YOURS or bool(ADDRESSED.intersection(tokens[max(start - 3, 0) : start]))


def finished(tokens: list[str]) -> bool:
    """Whether a word for finished work stands among these."""
    return any(token.startswith(FINISHED) for token in tokens)


def wanted(before: list[str]) -> bool:
    """Whether the words before a time order it by themselves: he wants or needs something and nothing after that
    describes it, or names the thing to finish right before the time, as in fix it."""
    close = before[-CLOSE_BY:]
    if WISHED.intersection(close) or (
        close and close[-1] in OBJECTS and (DONE_TO.intersection(close) or finished(close))
    ):
        return True
    wish = max((index for index, token in enumerate(before) if token in WISHED), default=-1)
    return wish >= 0 and not DESCRIBED.intersection(before[wish:])


def demanded(tokens: list[str]) -> bool:
    """Whether the words say what must be, needs to be or has to be, or what you or we need to do."""
    pairs = list(zip(tokens, [*tokens[1:], ""]))
    return any(
        first in DUTY or (first in OWED and then == "to") or (first in PEOPLE and then in WISHED)
        for first, then in pairs
    )


def ordered(tokens: list[str], start: int, end: int) -> bool:
    """Whether the sentence around a duration orders work to end by then. A lost limit is worse than a wrong one, which
    one command drops, so in 8 hours is a limit unless the words before it describe how a thing behaves, set a
    condition or complain, and nothing among them orders the work all the same."""
    before, after = tokens[:start], [token for token in tokens[end:] if token]
    if all(token in FILLERS for token in (*before, *after)) or wanted(before):
        return True
    if CONDITIONS.intersection(before) or before[:1] == ["why"] or COMPLAINED.intersection(tokens):
        return False
    lately = before[-NEAR:]
    around = [*lately, *after[:NEAR]]
    if demanded(around):
        return True
    if finished(around) and (PRESSED.intersection(around) or not DESCRIBED.intersection(lately)):
        return True
    if tokens[start] not in WITHIN:
        return False
    named = before[-1:] and before[-1] in OBJECTS and "will" not in before[-3:]
    return bool(named) or not (DESCRIBED | TOLD).intersection(lately)


def caught(words: str, now: datetime) -> Limit | None:
    """The first time limit in his typed words: a duration counted from now, or a clock time read in now's zone. A
    duration that only says how a thing behaves sets none."""
    for typed in sentences(typed_only(words)):
        tokens = [plain(token) for token in typed] + [""] * PAD
        for at in range(len(typed)):
            found = by_clock(tokens, at, now)
            if found is None:
                found = by_duration(tokens, at, now)
                if found is None or quoted(typed, found[1], found[2]):
                    continue
                if not (strong(tokens, found[1], found[2]) or ordered(tokens, found[1], found[2])):
                    continue
            return Limit(found[0].astimezone(UTC), " ".join(typed[found[1] : found[2]]).strip(EDGES))
    return None
