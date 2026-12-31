"""The number of each Codex account, for ``agentihooks codex --slot N``.

The number is the place of the account in one file of names. Names are only added at its end, so a number never
moves to another account, and the file never holds a token.
"""

import fcntl
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from hooks.context.account_sessions import CODEX_TOKEN_PREFIX
from scripts import aicode_tokens, session_bands
from scripts.cli_parser import ArgumentParser
from scripts.codex_quota import CodexQuota
from scripts.codex_router import TOKEN_ENV, CodexAccount, CodexAccountSource, RoutingError, refusal, token_accounts

FLAG = "--slot"
FILENAME = "codex-slots.json"
LOGIN = "agentihooks codex login {name}"
UNREADABLE = (
    "the Codex slot numbers in {path} cannot be read ({why}); repair the file, a list of account names in order"
)
NO_ACCOUNT = "no Codex account has slot '{chosen}'; slots: {slots}"
NOBODY = "no Codex account has a slot; sign in with agentihooks codex login NAME"
BOTH = "--slot and --route each pick the account; pass one"


def path() -> Path:
    home = os.environ.get("AGENTIHOOKS_HOME")
    return (Path(home) if home else Path.home() / ".agentihooks") / FILENAME


def take(args: list[str]) -> tuple[str | None, list[str]]:
    """The last slot asked for, empty when the flag names none and None without the flag, and the other arguments."""
    chosen: str | None = None
    kept: list[str] = []
    words = iter(args)
    for word in words:
        if word == FLAG:
            chosen = next(words, "")
        elif word.startswith(f"{FLAG}="):
            chosen = word.removeprefix(f"{FLAG}=")
        else:
            kept.append(word)
    return chosen, kept


def read() -> dict[str, int]:
    try:
        names: object = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RoutingError(UNREADABLE.format(path=path(), why=exc)) from exc
    listed = cast("list[object]", names) if isinstance(names, list) else [None]
    if not all(isinstance(name, str) for name in listed):
        raise RoutingError(UNREADABLE.format(path=path(), why="not a list of names"))
    return {str(name): at for at, name in enumerate(listed, 1)}


def number(names: Iterable[str]) -> dict[str, int]:
    """Give each name that has no number the next free one."""
    path().parent.mkdir(parents=True, exist_ok=True)
    with path().with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        listed = list(read())
        fresh = [name for name in dict.fromkeys(names) if name not in listed]
        if fresh:
            aicode_tokens.atomic_write(path(), json.dumps([*listed, *fresh]).encode(), 0o600)
        return read()


def _routed_session(environ: Mapping[str, str]) -> bool:
    """Whether this is a session the router started, which holds the token of its own account alone."""
    own = environ.get(TOKEN_ENV)
    return bool(own) and own in [value for name, value in environ.items() if name.startswith(CODEX_TOKEN_PREFIX)]


def _numbered(pool: Iterable[CodexAccount], readings: Mapping[str, CodexQuota | None], now: float) -> dict[str, int]:
    """Every number, after each account of the pool whose login is not expired got one, most week left first."""
    left: dict[str, float] = {}
    for account in pool:
        reading = readings.get(account.name)
        if account.is_token and not (reading and reading.expired):
            week = session_bands.left(reading.seven_day.used, reading.seven_day.resets_at, now) if reading else None
            left[account.name] = -1.0 if week is None else week
    names = sorted(left, key=lambda name: -left[name])
    numbers = read()
    return numbers if all(name in numbers for name in names) else number(names)


def assign(
    environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run, refresh: bool = True
) -> dict[str, int]:
    """Every number, after each account with a valid login and no number got one."""
    numbers = read()
    if _routed_session(environ) or all(account.name in numbers for account in token_accounts(environ)):
        return numbers
    source = CodexAccountSource(run, refresh=refresh)
    fresh = [account for account in source.pool(environ) if account.name not in numbers]
    now = time.time()
    return _numbered(fresh, source.readings(fresh, environ, now), now) if fresh else numbers


def shown(
    pool: Iterable[CodexAccount], readings: Mapping[str, CodexQuota | None], environ: Mapping[str, str], now: float
) -> dict[str, int]:
    """The numbers for a table that has read its accounts already; none when the file cannot be read or written."""
    try:
        return read() if _routed_session(environ) else _numbered(pool, readings, now)
    except (OSError, RoutingError):
        return {}


def _refusal(name: str, environ: Mapping[str, str]) -> str:
    """Why the login of an account cannot start a session, with the command that renews it; empty when it can."""
    reason = refusal(CodexAccount(name, f"{CODEX_TOKEN_PREFIX}{name}"), environ)
    login = LOGIN.format(name=name)
    return reason if not reason or login in reason else f"{reason}; run {login}"


def account(chosen: str, environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> str:
    """The name of the account a slot stands for; refuses a number nobody has and a login that cannot start."""
    found = {str(at): name for name, at in read().items()}
    if chosen not in found:
        found = {str(at): name for name, at in assign(environ, run).items()}
    if not found:
        raise RoutingError(NOBODY)
    if chosen not in found:
        slots = ", ".join(f"{at} {name}" for at, name in found.items())
        raise RoutingError(NO_ACCOUNT.format(chosen=chosen, slots=slots))
    name = found[chosen]
    reason = _refusal(name, environ)
    if reason:
        raise RoutingError(f"slot {chosen} is {name}: {reason}")
    return name


def routed(
    args: list[str], route: str, environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run
) -> tuple[str, list[str]]:
    """The route of a launch, the account of its slot when it names one, and its arguments without the slot."""
    chosen, kept = take(args)
    if chosen is None:
        return route, kept
    if route:
        raise RoutingError(BOTH)
    return account(chosen, environ, run), kept


def signed_in(name: str, token: str, environ: Mapping[str, str]) -> int:
    """The number of the account a login just stored; the accounts that were there before it are numbered with it."""
    assign({**environ, f"{CODEX_TOKEN_PREFIX}{name}": token}, refresh=False)
    return number([name])[name]


def main(args: list[str], environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> int:
    ArgumentParser(
        prog="agentihooks codex slots", description="The number of each Codex account, for agentihooks codex --slot N."
    ).parse_args(args)
    try:
        numbers = assign(environ, run)
    except RoutingError as exc:
        print(f"agentihooks codex slots: {exc}", file=sys.stderr)
        return 3
    if not numbers:
        print(f"agentihooks codex slots: {NOBODY}", file=sys.stderr)
        return 1
    width = max(map(len, numbers))
    for name, at in numbers.items():
        print(f"{at:>2}  {name:<{width}}  {_refusal(name, environ)}".rstrip())
    return 0
