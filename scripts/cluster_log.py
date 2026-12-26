"""Print the log of a throwaway cluster read from standard input with its keys and tokens hidden."""

import re
import sys

from hooks.secrets import redact

HIDDEN = "[REDACTED:cluster_key]"
CLUSTER_KEY = re.compile(
    r"\b[a-z0-9]{6}\.[a-z0-9]{16}\b"
    r"|LS0tLS1CRUdJTi[A-Za-z0-9+/=]*"
    r"|(?:key-data|certificate-?key|--token)[\"']?(?:\s*[:=]\s*|\s+)[\"']?[^\s\"']+",
    re.IGNORECASE,
)


def hidden(text: str) -> str:
    """The shared redactor knows neither the join token of a cluster nor the keys of its access file."""
    return redact(CLUSTER_KEY.sub(HIDDEN, text), mode="memory")


if __name__ == "__main__":
    sys.stdout.write(hidden(sys.stdin.buffer.read().decode(errors="replace")))
