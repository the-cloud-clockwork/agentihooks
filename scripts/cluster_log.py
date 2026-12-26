"""Print the log of a throwaway cluster read from standard input with its keys and tokens hidden."""

import re
import sys

from hooks.secrets import redact

HIDDEN = "[REDACTED:cluster_key]"
KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)", re.DOTALL)
CLUSTER_KEY = re.compile(
    r"\b[a-z0-9]{6}\.[a-z0-9]{16}\b"
    r"|LS0tLS1CRUdJTi[A-Za-z0-9+/=]*"
    r"|(?:key-data|certificate[ -]?key|--[a-z-]*(?:token|password|secret))[\"']?(?:\s*[:=]\s*|\s+)[\"']?[^\s\"']+",
    re.IGNORECASE,
)


def hidden(text: str) -> str:
    """The shared redactor knows neither the join token of a cluster nor the keys of its access file. It reads line by
    line, since its time grows with the square of a long text, so a key block of many lines is hidden first."""
    clean = CLUSTER_KEY.sub(HIDDEN, KEY_BLOCK.sub(HIDDEN, text))
    return "".join(redact(line, mode="memory") for line in clean.splitlines(keepends=True))


if __name__ == "__main__":
    sys.stdout.write(hidden(sys.stdin.buffer.read().decode(errors="replace")))
