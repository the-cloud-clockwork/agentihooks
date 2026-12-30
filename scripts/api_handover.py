"""Hand the API endpoint and token a caller runs on to the agent it starts, through one private file that the launcher
reads and removes as its first act."""

import atexit
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from scripts.routing import claude_api

SUFFIX = ".apienv"
ACCESS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_CUSTOM_HEADERS")
MODEL_NAME = re.compile(r"ANTHROPIC_(?:[A-Z0-9]+_)*MODEL")
HELD = "agentihooks_api_env"
OWN_SET = '[ -n "${ANTHROPIC_BASE_URL:-}" ] && [ -n "${ANTHROPIC_AUTH_TOKEN:-}${ANTHROPIC_API_KEY:-}" ]'
OWN_KEY = '[ -n "${ANTHROPIC_API_KEY:-}" ]'


class Lines(NamedTuple):
    """The launcher lines of a handover: the first act, the exports after the env files and the end of the agent."""

    take: str = ""
    export: str = ""
    drop: str = ""


def values(mode: str, agent: str, environ: Mapping[str, str]) -> dict[str, str]:
    if mode != "api" or agent != "claude" or claude_api.provider(environ) not in ("gateway", "anthropic-key"):
        return {}
    return {name: value for name, value in environ.items() if value and (name in ACCESS or MODEL_NAME.fullmatch(name))}


def _file(launcher: Path) -> Path:
    return launcher.with_suffix(SUFFIX)


def lines(launcher: Path, handed: Mapping[str, str]) -> Lines:
    """A pane with its own endpoint and credential keeps them; half a set is replaced whole, so a token never meets
    the endpoint of another."""
    if not handed:
        return Lines()
    path = shlex.quote(str(_file(launcher)))
    own = OWN_SET if handed.get("ANTHROPIC_BASE_URL") else f"{{ {OWN_KEY} || {{ {OWN_SET}; }}; }}"
    names = " ".join(sorted({*ACCESS, *handed}))
    return Lines(
        take=f"{HELD}=\nif [ -f {path} ]; then {{ {own}; }} || {HELD}=$(cat {path}); rm -f {path}; fi\n",
        export=f'[ -z "${HELD}" ] || {{ unset {" ".join(ACCESS)}; eval "${HELD}"; {HELD}=1; }}\n',
        drop=f'[ -z "${HELD}" ] || unset {names}\n',
    )


def write(launcher: Path, handed: Mapping[str, str]) -> None:
    if not handed:
        return
    path = _file(launcher)
    atexit.register(discard, launcher)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        stream.writelines(f"export {name}={shlex.quote(value)}\n" for name, value in handed.items())


def discard(launcher: Path) -> None:
    _file(launcher).unlink(missing_ok=True)
