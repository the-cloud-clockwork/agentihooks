"""Keeps the error that ends a hive drain in the home of the hive, since the output of the drain leaves with its pod."""

import os
import re
import sys
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from hooks.secrets import redact
from scripts.hive import registry

LOG = "hive-drain-failures.log"
SHORTEST_VALUE = 8
URL_LOGIN = re.compile(r"://[^/\s@]+@")


def log_path(environ: Mapping[str, str]) -> Path:
    return registry.home(environ) / "logs" / LOG


def keep(error: BaseException, environ: Mapping[str, str]) -> None:
    """Adds error to the log and never raises, so the caller can raise error again whatever the disk answers."""
    try:
        from scripts.swarm.commands import hive_id

        text = _masked("".join(traceback.format_exception(error)), environ)
        at = datetime.now(UTC).isoformat(timespec="seconds")
        path = log_path(environ)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", errors="backslashreplace") as log:
            log.write(f"{at} the drain of hive {hive_id()} on pod {registry.member_name()} failed\n{text}")
    except Exception as exc:
        print(f"hive drain: its error could not be kept ({type(exc).__name__}: {exc})", file=sys.stderr)


def _masked(text: str, environ: Mapping[str, str]) -> str:
    """text without a secret, the login of a URL or the value of an environment variable; paths that exist stay, as
    the traceback names its files by them."""
    held = {name: value for name, value in environ.items() if len(value) >= SHORTEST_VALUE}
    for name, value in sorted(held.items(), key=lambda item: len(item[1]), reverse=True):
        if not os.path.exists(value):
            text = text.replace(value, f"[REDACTED:{name}]").replace(repr(value)[1:-1], f"[REDACTED:{name}]")
    return URL_LOGIN.sub("://[REDACTED]@", redact(text, mode="strict"))
