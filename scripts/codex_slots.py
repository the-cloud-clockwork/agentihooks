"""The Codex login slots: numbered places, each holding the saved login of one account.

A slot names the folder ``agentihooks codex login`` keeps for its account, which ``agentihooks codex refresh`` alone
renews. This module reads the access token there and never the renewal key, so no session can use that key up.
"""

import contextlib
import fcntl
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from hooks.context.account_sessions import CODEX_TOKEN_PREFIX, codex_sessions_by_account
from scripts import aicode_tokens, codex_login, codex_router, openbao_kv, session_bands
from scripts.codex_quota import CodexQuota
from scripts.codex_router import CodexAccount, CodexAccountSource, RoutingError

FLAG = "--slot"
SLOTS_ENV = "AGENTIHOOKS_CODEX_LOGIN_SLOTS"
DEFAULT_SLOTS = 5
FILENAME = "codex-slots.json"
WARN_S = 3 * 24 * 3600
SIGN_IN = "agentihooks codex login --slot {number}"
RANGE = "Codex slot '{number}' is outside 1 to {cap}"
EMPTY = f"Codex slot {{number}} holds no login; run {SIGN_IN}"
EXPIRED = f"the login of Codex slot {{number}} ({{name}}) expired; run {SIGN_IN}"
ENDS = f"the login of Codex slot {{number}} ({{name}}) ends {{ends}}; unless it is renewed before, run {SIGN_IN}"
UNREADABLE = "the Codex slots in {path} cannot be read ({why}); repair or remove that file"
BOTH = "--slot and --route each pick the account; pass one"
OTHER = (
    "the sign in was for another account than the one saved as {name}, which is unchanged; to replace it, run "
    "agentihooks codex logout {name} first"
)
ELSEWHERE = "that account is already in Codex slot {number} ({name}); run agentihooks codex login --slot {number}"
NO_EMAIL = "the sign in names no email; run agentihooks codex login EMAIL"
IN_USE = "Codex slot {number} ({name}) is {used}; end them first"
REMOVED = "Codex slot {number} is empty; {name} stays in the pool, agentihooks codex logout {name} removes it there too"
FREE = "free"


def path() -> Path:
    home = os.environ.get("AGENTIHOOKS_HOME")
    return (Path(home) if home else Path.home() / ".agentihooks") / FILENAME


def numbers() -> range:
    try:
        cap = int(os.environ.get(SLOTS_ENV) or DEFAULT_SLOTS)
    except ValueError:
        cap = DEFAULT_SLOTS
    return range(1, max(1, cap) + 1)


def checked(chosen: str) -> int:
    if not chosen.isdecimal() or int(chosen) not in numbers():
        raise RoutingError(RANGE.format(number=chosen, cap=numbers()[-1]))
    return int(chosen)


def read() -> dict[int, str]:
    """The account name of each slot that holds one."""
    try:
        found: object = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RoutingError(UNREADABLE.format(path=path(), why=exc)) from exc
    slots = cast("dict[str, object]", found) if isinstance(found, dict) else {"": found}
    if not all(number.isdecimal() and isinstance(name, str) for number, name in slots.items()):
        raise RoutingError(UNREADABLE.format(path=path(), why="not a name for each number"))
    return {int(number): str(name) for number, name in slots.items()}


@contextlib.contextmanager
def editing() -> Generator[dict[int, str]]:
    """The slots under their lock; what the block leaves in them is stored when it ends without an error."""
    path().parent.mkdir(parents=True, exist_ok=True)
    with path().with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        slots = read()
        yield slots
        aicode_tokens.atomic_write(path(), json.dumps(slots).encode(), 0o600)


def _claims(token: str) -> Mapping[str, Any]:
    return cast("Callable[[str], dict[str, Any]]", codex_router._claims)(token)  # pyright: ignore[reportPrivateUsage]


def _ends(token: str) -> float:
    """When a token expires; never for one that carries no date."""
    exp = _claims(token).get("exp")
    return float(exp) if isinstance(exp, int | float) else math.inf


def _date(token: str) -> str:
    ends = _ends(token)
    return codex_login.UNKNOWN if ends == math.inf else time.strftime(codex_login.EXPIRY_FORMAT, time.gmtime(ends))


def _login(name: str) -> dict[str, Any]:
    return codex_login._tokens(codex_login.homes() / name)  # pyright: ignore[reportPrivateUsage]


def saved(name: str, environ: Mapping[str, str], now: float) -> str:
    """The newest access token of an account: from its folder or this shell, else from OpenBao, where another machine
    that renews the account leaves it."""
    env_name = f"{CODEX_TOKEN_PREFIX}{name}"
    found = [str(_login(name).get("access_token") or ""), environ.get(env_name, "")]
    bao = openbao_kv.from_env(environ)
    if bao and not any(token and _ends(token) > now for token in found):
        with contextlib.suppress(openbao_kv.OpenBaoError):
            found.append(openbao_kv.read(bao, openbao_kv.codex_creds(environ))[0].get(env_name, ""))
    return max(filter(None, found), key=_ends, default="")


def _routed_session(environ: Mapping[str, str]) -> bool:
    """Whether this is a session the router started, which holds the token of its own account alone."""
    own = environ.get(codex_router.TOKEN_ENV)
    return bool(own) and own in [value for name, value in environ.items() if name.startswith(CODEX_TOKEN_PREFIX)]


def _week_left(reading: CodexQuota | None, now: float) -> float | None:
    return session_bands.left(reading.seven_day.used, reading.seven_day.resets_at, now) if reading else None


def filled(
    environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run, refresh: bool = True
) -> dict[int, str]:
    """The slots; the first call moves the accounts that are signed in already into them, most week left first."""
    if path().exists() or _routed_session(environ) or not codex_router.token_accounts(environ):
        return read()
    now, source = time.time(), CodexAccountSource(run, refresh=refresh)
    pool = source.pool(environ)
    readings = source.readings(pool, environ, now)
    left: dict[str, float] = {}
    for account in pool:
        reading = readings.get(account.name)
        if not (reading and reading.expired):
            week = _week_left(reading, now)
            left[account.name] = -1.0 if week is None else week
    if not left:
        return {}
    with editing() as slots:
        if not slots:
            slots.update(zip(numbers(), sorted(left, key=lambda name: -left[name]), strict=False))
    return slots


def _admit(number: int, name: str, environ: Mapping[str, str], run: Callable[..., Any]) -> None:
    """Refuse a login the service refuses, and a worker on the account of a live master past the worker line."""
    from scripts.routing import reservation

    account = CodexAccount(name, f"{CODEX_TOKEN_PREFIX}{name}")
    reading = codex_router.quotas([account], environ).get(name)
    if reading and reading.expired:
        reading = cast("Callable[..., CodexQuota | None]", codex_router.probe)(account, environ, run)
        if reading and reading.expired:
            raise RoutingError(EXPIRED.format(number=number, name=name))
    if environ.get(reservation.AGENT_NAME) and not reservation.is_master_session(environ):
        gate = reservation.slot_gate("codex", environ)
        if gate.closes(name, _week_left(reading, time.time())):
            raise RoutingError(gate.reason)


def start(chosen: str, environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> tuple[str, str]:
    """The account of a slot and the access token a session on it starts with."""
    number, now = checked(chosen), time.time()
    name = filled(environ, run).get(number, "")
    token = saved(name, environ, now) if name else ""
    if not token:
        raise RoutingError(EMPTY.format(number=number))
    if _ends(token) <= now:
        raise RoutingError(EXPIRED.format(number=number, name=name))
    _admit(number, name, {**environ, f"{CODEX_TOKEN_PREFIX}{name}": token}, run)
    if _ends(token) - now < WARN_S:
        ends = ENDS.format(number=number, name=name, ends=_date(token))
        print(f"agentihooks codex: warning: {ends}", file=sys.stderr)
    return name, token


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


def routed(
    args: list[str], route: str, environ: dict[str, str], run: Callable[..., Any] = subprocess.run
) -> tuple[str, list[str], dict[str, str]]:
    """The route, arguments and environment of a launch, with those of its slot when it names one."""
    chosen, kept = take(args)
    if chosen is None:
        return route, kept, environ
    if route:
        raise RoutingError(BOTH)
    name, token = start(chosen, environ, run)
    return f"{codex_router.SLOT_ROUTE}{name}", kept, {**environ, f"{CODEX_TOKEN_PREFIX}{name}": token}


def _owner(tokens: Mapping[str, Any]) -> tuple[str, str]:
    """The ChatGPT account id and the email a login belongs to, each empty when it names none."""
    access, identity = _claims(str(tokens.get("access_token") or "")), _claims(str(tokens.get("id_token") or ""))
    account_id = cast("Callable[..., str]", codex_router._chatgpt_account_id)  # pyright: ignore[reportPrivateUsage]
    profile = access.get(codex_router.OPENAI_PROFILE_CLAIM) or identity
    return account_id(access), str(profile.get("email") or "").lower()


def _same(one: tuple[str, str], other: tuple[str, str]) -> bool | None:
    """Whether two logins belong to one account; None when one of them does not say."""
    if not (one[0] and other[0]):
        return None
    return one[0] == other[0] and (not (one[1] and other[1]) or one[1] == other[1])


def _kept(name: str, environ: Mapping[str, str]) -> Mapping[str, Any]:
    return _login(name) or {"access_token": environ.get(f"{CODEX_TOKEN_PREFIX}{name}", "")}


def _place(
    slug: str, number: int | None, signed: tuple[str, str], slots: Mapping[int, str], environ: Mapping[str, str]
) -> tuple[str, int]:
    """The account name and the slot of a sign in, 0 when it names no slot and all are taken."""
    own = (at for at, name in slots.items() if _same(signed, _owner(_kept(name, environ))))
    held = next(own, 0) or next((at for at, name in slots.items() if name == slug), 0)
    if number is None:
        place = held or next((at for at in numbers() if at not in slots), 0)
        return slots.get(place, slug), place
    if number in slots:
        return slots[number], number
    if held:
        raise RoutingError(ELSEWHERE.format(number=held, name=slots[held]))
    if not signed[1]:
        raise RoutingError(NO_EMAIL)
    return aicode_tokens.slug(signed[1]), number


def settle(
    slug: str,
    number: int | None,
    tokens: Mapping[str, Any],
    environ: Mapping[str, str],
    keep: Callable[[str], object],
) -> tuple[str, int]:
    """Save a finished sign in with ``keep`` under its account name and give it its slot, both under the slot lock. A
    saved login never becomes one of another account, so a sign in for another one is refused."""
    signed = _owner(tokens)
    with editing() as slots:
        name, place = _place(slug, number, signed, slots, environ)
        if _same(signed, _owner(_kept(name, environ))) is False:
            raise RoutingError(OTHER.format(name=name))
        keep(name)
        if place:
            slots[place] = name
    return name, place


def _used(name: str, sessions: Mapping[str, int]) -> str:
    count = sessions.get(name, 0)
    if not count:
        return FREE
    registry = cast("Callable[[], dict[str, dict[str, Any]]]", codex_router._registry)()  # pyright: ignore[reportPrivateUsage]
    live = [info for info in registry.values() if info.get("account") == name and info.get("status") != "closed"]
    who = ", ".join(sorted({str(info["name"]) for info in live if info.get("name")}))
    return f"in use by {count} session{'s' if count > 1 else ''}{f' ({who})' if who else ''}"


def listing(environ: Mapping[str, str], run: Callable[..., Any] = subprocess.run) -> int:
    slots, now, sessions = filled(environ, run), time.time(), codex_sessions_by_account()
    tokens = {name: token for name in slots.values() if (token := saved(name, environ, now))}
    active = {**environ, **{f"{CODEX_TOKEN_PREFIX}{name}": token for name, token in tokens.items()}}
    pool = [CodexAccount(name, f"{CODEX_TOKEN_PREFIX}{name}") for name in tokens]
    fresh = cast("Callable[..., dict[str, CodexQuota | None]]", codex_router.fresh_quotas)
    readings = fresh(pool, active, now, run)
    for number in sorted({*numbers(), *slots}):
        name = slots.get(number)
        if name is None:
            print(f"slot {number}: empty")
            continue
        token = tokens.get(name, "")
        week = _week_left(readings.get(name), now)
        left = codex_login.UNKNOWN if week is None else f"{week:.0f}% left"
        ends = f"{'ended' if _ends(token) <= now else 'ends'} {_date(token)}" if token else "no login"
        auth = cast("dict[str, Any]", _claims(token).get(codex_router.OPENAI_AUTH_CLAIM) or {})
        plan = auth.get("chatgpt_plan_type")
        print(
            f"slot {number}: {name}, plan {plan or codex_login.UNKNOWN}, week {left}, {ends}, {_used(name, sessions)}"
        )
    return 0


def remove(number: int) -> int:
    checked(str(number))
    with editing() as slots:
        name = slots.pop(number, None)
        if name is None:
            raise RoutingError(EMPTY.format(number=number))
        used = _used(name, codex_sessions_by_account())
        if used != FREE:
            raise RoutingError(IN_USE.format(number=number, name=name, used=used))
    print(REMOVED.format(number=number, name=name))
    return 0


def forget(names: Iterable[str]) -> None:
    """Empty the slots of accounts that were logged out."""
    gone = set(names)
    if not gone.isdisjoint(read().values()):
        with editing() as slots:
            for number in [number for number, name in slots.items() if name in gone]:
                print(f"Codex slot {number} is empty: {slots.pop(number)} was logged out")
