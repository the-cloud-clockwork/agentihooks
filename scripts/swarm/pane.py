import hashlib
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PaneObservation:
    state: str
    prompt_title: str = ""
    typed: str = ""
    provider_error: str = ""
    provider_checked: bool = field(default=False, compare=False)
    provider_error_id: str = ""
    content_refusal: bool = False


REPLY_HEADS = ("●", "⎿")
LOGIN_ERRORS = {"claude": ("Login reached its time limit · Please run /login",)}
LOGIN_REVOKED = "OAuth token revoked · Please run /login"
LOGIN_EXPIRED = {"claude": ("Login expired · Please run /login", LOGIN_REVOKED)}
LOGIN_MARKS = "●⎿ \t\r\f\v"
PROVIDER_ERRORS = {
    "claude": (
        r"API Error: (?:500|502|503|504|529)\b",
        r"Unable to connect to API",
        r"Connection error\.",
    ),
    "codex": (
        r"stream disconnected before completion",
        r"unexpected status (?:500|502|503|504)\b",
        r"error sending request for url",
        r"(?m)^\W*(Selected model is at capacity)",
    ),
    "copilot": (
        r"Request failed with status code (?:500|502|503|504)\b",
        r"Failed to connect to (?:the )?model provider",
    ),
}


def content_refusal(harness: str, text: str) -> bool:
    if harness != "codex":
        return False
    plain = ESCAPE.sub("", text)
    notices = list(re.finditer(r"(?m)^ⓘ This content can[’']t be shown\s*$", plain))
    if not notices:
        return False
    tail = plain[notices[-1].end() :]
    return len(re.findall(r"(?m)^› ", tail)) == 1 and not re.search(r"(?m)^• ", tail) and not selection_prompt(text)


def refusal_input(text: str) -> str:
    typed = typed_input(text)
    return "" if typed == "Ask Codex to do anything" else typed


def provider_error(harness: str, text: str) -> str:
    plain = ESCAPE.sub("", text)
    for pattern in PROVIDER_ERRORS.get(harness, ()):
        if match := re.search(pattern, plain, re.I):
            return match.group(match.lastindex or 0)
    return ""


def _last_reply(text: str) -> str:
    """The last reply above the input box, without its mark."""
    lines = ESCAPE.sub("", text).splitlines()
    marks = [i for i, line in enumerate(lines) if INPUT_MARK.match(line)]
    above = lines[: marks[-1]] if marks else lines
    heads = [line.lstrip(LOGIN_MARKS).rstrip() for line in above if line.lstrip()[:1] in REPLY_HEADS]
    return heads[-1] if heads else ""


def login_limit(harness: str, text: str) -> str:
    """The Claude login error the last reply above the input box shows whole, or empty."""
    last = _last_reply(text)
    return next((error for error in LOGIN_ERRORS.get(harness, ()) if error == last), "")


def login_expired(harness: str, text: str) -> str:
    """The Claude line of a login that ended, was emptied or was refused before its end, when it is the whole last
    reply above the input box."""
    last = _last_reply(text)
    return next((error for error in LOGIN_EXPIRED.get(harness, ()) if error == last), "")


def provider_error_id(harness: str, text: str) -> str:
    lines = [line.strip() for line in ESCAPE.sub("", text).splitlines() if provider_error(harness, line)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest() if lines else ""


def selection_prompt(text: str) -> str:
    plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    raw = [line.strip() for line in plain.splitlines()]
    lines = [line for line in raw if line]
    confirmations = [
        i for i, line in enumerate(lines) if re.search(r"enter\s+(?:to\s+)?(?:confirm|select|continue)", line, re.I)
    ]
    if not confirmations:
        return ""
    if any(
        not re.match(r"(?:esc(?:ape)?\b|[↑↓←→]|use .*arrow)", line, re.I) for line in lines[confirmations[-1] + 1 :]
    ):
        return ""
    choices = [i for i, line in enumerate(lines) if CHOICE.match(line)]
    if not choices:
        return ""
    questions = [line[: line.rindex("?") + 1] for line in lines[: choices[-1]] if "?" in line]
    return questions[-1] if questions else _heading(raw)


CHOICE = re.compile(r"[❯›→>]\s+\S")


def _heading(raw):
    """A prompt without a question is titled by the first line of the paragraph just above its choices."""
    above = raw[: next((i for i, line in enumerate(raw) if CHOICE.match(line)), 0)]
    while above and not above[-1]:
        above.pop()
    start = max((i + 1 for i, line in enumerate(above) if not line), default=0)
    return above[start] if above else ""


INPUT_MARK = re.compile(r"\s*[❯›]\s?")
INPUT_RULE = re.compile(r"\s*─{3,}\s*$")
SGR = re.compile(r"\x1b\[([0-9;]*)m")
ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def typed_input(text: str) -> str:
    """The text typed into the agent's input line: the last line opening on an input marker, through its box's closing rule."""
    return _input_line(_undimmed(text))


def suggested_input(text: str) -> str:
    """The faint suggestion in an input line nobody typed into; empty when text was typed there."""
    return "" if typed_input(text) else _input_line(ESCAPE.sub("", text))


def _input_line(text: str) -> str:
    lines = text.splitlines()
    marks = [i for i, line in enumerate(lines) if INPUT_MARK.match(line)]
    if not marks:
        return ""
    box = lines[marks[-1] :]
    end = next((i for i, line in enumerate(box) if INPUT_RULE.match(line)), 1)
    box[0] = INPUT_MARK.sub("", box[0], count=1)
    return "\n".join(line.strip() for line in box[:end] if line.strip())


def _undimmed(text):
    """Placeholder hints render faint, so faint text is dropped and only its line breaks kept."""
    parts = SGR.split(text)
    out, faint = [parts[0]], False
    for params, segment in zip(parts[1::2], parts[2::2]):
        faint = _faint_after(faint, params)
        out.append("\n" * segment.count("\n") if faint else segment)
    return ESCAPE.sub("", "".join(out))


def _faint_after(faint, params):
    codes = iter([int(code) if code else 0 for code in params.split(";")])
    for code in codes:
        if code in (38, 48, 58):
            for _ in range(1 if next(codes, None) == 5 else 3):
                next(codes, None)
            continue
        faint = (faint or code == 2) and code not in (0, 22)
    return faint
