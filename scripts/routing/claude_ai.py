"""Standalone Claude sessions on the stored claude ai logins: a slot's credentials, never its claim."""

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from scripts import aicode_tokens, front_door_route, master_login_history, master_logins, openbao_kv
from scripts import master_claude_login as login
from scripts.claude_config import ROUTE_FOLDER, claude_home, claude_json, outside_login
from scripts.profiles import binding
from scripts.routing import launch_override, native_login, reservation, slot_links
from scripts.swarm import seat_classes

ROUTE = "claude-ai"
STORE = "CLAUDE_SECURESTORAGE_CONFIG_DIR"
EMPTY = "no claude ai login is stored: run agentihooks claude login --master"
NONE = "no usable claude ai login: {reasons}"
SPENT = "{account} has {left:.0f}% left"
RESERVED = "{account} is the primary login reserve at {left:.0f}% of the week left"
SLOT = "--slot"
NO_SLOT = "{folder} is the login folder of no slot"


def _candidates(bao: openbao_kv.OpenBao | None) -> list[tuple[int, str, Mapping[str, str]]]:
    offered = login._offered(bao)
    return [(number, login.login_account(number, copy), copy) for number, copy in offered.items()]


def _restored(number: int, copy: Mapping[str, str], name: str) -> None:
    with login._locked(login.root(number)) as folder:
        if login._inside(folder, name):  # pyright: ignore[reportPrivateUsage]
            return
        target = login.home(number)
        target.mkdir(mode=login.PRIVATE_DIR, exist_ok=True)
        login._aside(folder, target)  # pyright: ignore[reportPrivateUsage]
        if not login.holders(folder):
            login.restore(copy, target)


def _home(environ: Mapping[str, str], number: int) -> Path:
    name = aicode_tokens.slug(environ.get("AGENTIHOOKS_AGENT_NAME") or f"pid-{os.getpid()}")
    with login._locked(Path(login.hooks_config.AGENTIHOOKS_HOME) / ROUTE_FOLDER / name) as folder:
        account = login._read(login.home(number) / login.CONFIG).get(login.ACCOUNT)
        source = outside_login(environ)
        config = {**login._read(claude_json(source)), login.ACCOUNT: account}
        target = slot_links.build(folder, claude_home(source), config)
    report = environ.get(binding.REPORT)
    if report and binding.pending(Path(report)):
        binding.rehome(Path(report), target)
    return target


def session(environ: Mapping[str, str], target: Path, found: str) -> dict[str, str]:
    number = next((number for number in login.numbers() if login.home(number) == target), None)
    if number is None:
        raise login.LoginRefused(NO_SLOT.format(folder=target))
    folder = str(Path.cwd())
    return {
        **login.child(environ, _home(environ, number), found),
        STORE: str(target),
        "PWD": folder,
        "AGENTIHOOKS_CALLER_CWD": folder,
    }


def _slot(args: list[str]) -> tuple[str | None, list[str]]:
    chosen: str | None = None
    kept = list[str]()
    flags = iter(args)
    for flag in flags:
        if flag == SLOT:
            chosen = next(flags, "")
        elif flag.startswith(f"{SLOT}="):
            chosen = flag.removeprefix(f"{SLOT}=")
        else:
            kept.append(flag)
    return chosen, kept


def _number(chosen: str) -> int:
    if not chosen.isdecimal() or int(chosen) not in login.numbers():
        raise login.LoginRefused(login.SLOT_RANGE.format(number=chosen, cap=login.MAX_SLOTS))
    return int(chosen)


def _spent(environ: Mapping[str, str], found: str, now: float) -> str:
    left = master_logins.left(found, now)
    if reservation.primary_reserved(found, left, environ):
        return RESERVED.format(account=found, left=left)
    return SPENT.format(account=found, left=left) if login.drained(found, now) else ""


def prepare(environ: Mapping[str, str], cwd: Path, slot: int | None = None) -> tuple[dict[str, str], str, int]:
    environ = outside_login(environ)
    refused = login.refusal(claude_home(environ), cwd)
    if refused:
        raise login.LoginRefused(refused)
    bao = openbao_kv.from_env(environ)
    candidates = _candidates(bao)
    if slot is not None:
        candidates = [found for found in candidates if found[0] == slot]
        if not candidates:
            raise login.LoginRefused(login.EMPTY.format(number=slot))
    if not candidates:
        raise login.LoginRefused(EMPTY)
    now, reasons = time.time(), list[str]()
    if slot is None:
        order = login.in_order({number: found for number, found, _ in candidates}, now)
        candidates.sort(key=lambda candidate: order.index(candidate[0]))
    spent = {number: "" if slot is not None else _spent(environ, found, now) for number, found, _ in candidates}
    for number, found, copy in sorted(candidates, key=lambda candidate: bool(spent[candidate[0]])):
        _restored(number, copy, environ.get("AGENTIHOOKS_AGENT_NAME", ""))
        child = session(environ, login.home(number), found)
        try:
            native_login.check(child, found)
        except native_login.LoginError as exc:
            login.note(login.root(number), login.home(number), "refused", master_login_history.CHECK)
            reasons.append(f"{found}: {exc}")
            continue
        if spent[number]:
            print(f"[agenti] {spent[number]}; routing on it anyway", file=sys.stderr)
        return child, found, number
    raise login.LoginRefused(NONE.format(reasons="; ".join(reasons)))


def _front(environ: Mapping[str, str], cwd: Path, first: int = 0) -> tuple[dict[str, str], str, int]:
    start = {"first": first} if first else {}
    target, found = login.prepare(environ, cwd, first=first) if first else login.prepare(environ, cwd)
    child = session(environ, target, found)
    try:
        native_login.check(child, found)
        if native_login.rejected(child, found):
            raise native_login.LoginError(native_login.EXPIRED)
    except native_login.LoginError as exc:
        login.note(target.parent, target, "refused", master_login_history.CHECK)
        expired = str(exc) == native_login.EXPIRED
        kept = (target, found) if expired and login.healed(target, environ, found) else None
        moved = kept or (login.move(environ, cwd, target, **start) if expired else None)
        if moved is None:
            login.release(target, environ)
            raise login.LoginRefused(str(exc)) from exc
        target, found = moved
        child = session(environ, target, found)
    number = next(number for number in login.numbers() if login.home(number) == target)
    return child, found, number


def launch_claude(binary: str, args: list[str], environ: Mapping[str, str], report: str) -> None:
    from scripts.claude_quota_balancer import RoutingError
    from scripts.hive.account_slots import execute
    from scripts.install import _claude_command, _write_route_report
    from scripts.routing.model_route import settled

    chosen, args = _slot([arg for arg in args if arg != front_door_route.FORCED])
    held, args = front_door_route.class_login(args)
    carried = [front_door_route.CLASS_LOGIN, held] if held else []
    first = [number] if (number := seat_classes.slot(held)) else []
    try:
        title = next((args[index + 1] for index, flag in enumerate(args[:-1]) if flag == "--name"), "")
        front = front_door_route.check(environ.get("AGENTIHOOKS_PROFILE", ""), title, carried)
        if front and environ.get("AGENTIHOOKS_AGENT_NAME"):
            child, found, number = _front(environ, Path.cwd(), *first)
        elif chosen is None:
            child, found, number = prepare(environ, Path.cwd())
        else:
            child, found, number = prepare(environ, Path.cwd(), _number(chosen))
    except login.LoginRefused as exc:
        raise RoutingError(str(exc)) from exc
    args, swap = settled([*login.SETTINGS, *args], found, child)
    _write_route_report(report, status="routed", account=found, placement="forced", **swap)
    print(f"[agenti] account={found} route={ROUTE} slot={number}", flush=True)
    execute(
        "claude",
        found,
        child,
        lambda env: launch_override.execvpe("claude", _claude_command(binary, args), env),
    )
