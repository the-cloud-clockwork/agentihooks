import re
from contextvars import ContextVar

LAST: ContextVar[tuple[str, dict[str, str]] | None] = ContextVar("github_response", default=None)
BLOCK = re.compile(r"\AHTTP/\S+ \d{3}[^\r\n]*\r?\n(?P<headers>(?:[^\r\n]+\r?\n)*)\r?\n")


def headers(output: str | bytes | None) -> dict[str, str]:
    text = output.decode(errors="replace") if isinstance(output, bytes) else output or ""
    match = BLOCK.match(text)
    if match is None:
        return {}
    return {
        key.strip().lower(): value.strip()
        for line in match["headers"].splitlines()
        for key, separator, value in [line.partition(":")]
        if separator
    }


def body(output: str | bytes) -> str | bytes:
    text = output.decode(errors="replace") if isinstance(output, bytes) else output
    match = BLOCK.match(text)
    if match is None:
        return output
    return output[len(text[: match.end()].encode()) :] if isinstance(output, bytes) else output[match.end() :]


def remember(endpoint: str, output: str | bytes | None) -> None:
    LAST.set((endpoint, headers(output)))


def latest(endpoint: str) -> dict[str, str]:
    found = LAST.get()
    return found[1] if found is not None and found[0] == endpoint else {}


def reset(found: dict[str, str], now: float) -> float | None:
    try:
        retry = float(found.get("retry-after", "0"))
        exhausted = found.get("x-ratelimit-remaining") == "0"
        until = float(found["x-ratelimit-reset"]) if exhausted else 0.0
        return max(until, now + retry) if until > now or retry > 0 else None
    except (ValueError, KeyError):
        return None
