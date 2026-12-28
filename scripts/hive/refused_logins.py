"""The masters and slaves of this machine whose login slot holds a login the service refused, as the mark of its stored
record says. Such a login never answers again, so once another stored login answered a probe, each beat of the hive
service marks the slot failed, which a launch then tries last, and leaves one reading of each such session in the store:
the slot, whether the session shows the dead login line, and the words of the operator that wait there. The tick ends
the session on that reading and starts its seat again. While no other login answers nothing is left and the seat stays."""

import os
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.context import account_sessions, operator_words
from hooks.secrets import redact
from scripts import herdr_host, openbao_kv
from scripts import master_claude_login as login
from scripts.profiles import homes
from scripts.swarm import idle, pane, typed_time

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord

TAIL_LINES = 40
READ_S = 5.0
ANSWER_S = 300.0
TRY_AGAIN_S = 120.0
BEFORE_S = 60.0
NAME, FOLDER = b"AGENTIHOOKS_AGENT_NAME", login.SELECTORS[1].encode()
FAILED = "hive refused logins failed ({kind}: {error}); retrying next beat"
_answered: dict[int, float] = {}
_tried: dict[int, float] = {}


def refused(number: int) -> bool:
    """Whether slot ``number`` here still holds the login whose renewal key the service refused. A slot that took
    another login, or whose login file was emptied, is not refused."""
    return bool(login.slot_grant(number).get("accessToken")) and login.dead(number)


def _named(entry: Path) -> tuple[str, str]:
    """The agent name and the login folder a process was started with, each empty when it has none."""
    found = {name: value for name, _, value in (part.partition(b"=") for part in _environ(entry))}
    return found.get(NAME, b"").decode(), found.get(FOLDER, b"").decode()


def _environ(entry: Path) -> list[bytes]:
    try:
        return (entry / "environ").read_bytes().split(b"\0")
    except OSError:
        return []


def sessions(proc: Path = homes.PROC) -> dict[str, int]:
    """Each named Claude session of this machine that runs on a refused slot, with that slot: the holders of the slot,
    and the sessions that read its login without a claim, as a slave does."""
    slots = {str(login.home(number)): number for number in login.numbers() if refused(number)}
    if not slots:
        return {}
    found = {name: number for number in slots.values() for name in login.holders(login.root(number))}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        name, folder = _named(entry)
        claude = name and folder in slots and account_sessions._is_interactive_claude(int(entry.name), proc)  # pyright: ignore[reportPrivateUsage]
        if claude:
            found[name] = slots[folder]
    return found


def _candidates(named: Mapping[int, str], now: float) -> list[int]:
    return [
        number
        for number in login.in_order(named, now)
        if not refused(number) and not login.failed(number) and not login.drained(named[number], now)
    ]


def _answers(environ: Mapping[str, str], number: int) -> bool:
    """Whether the service answers a small request on the login of slot ``number``, taken from its record first where
    this machine holds no file of it."""
    from scripts.routing import claude_ai, native_login

    target = login.home(number)
    try:
        if not login.slot_grant(number):
            target.mkdir(mode=login.PRIVATE_DIR, parents=True, exist_ok=True)
            login.recover(target, environ)
        account = login.login_account(number)
        return native_login.answered(claude_ai.session(environ, target, account), account)
    except (OSError, ValueError, login.LoginRefused, openbao_kv.OpenBaoError, subprocess.SubprocessError) as exc:
        print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
        return False


def probe(environ: Mapping[str, str], offered: Mapping[int, str]) -> None:
    """Find the next login that answers while a session here runs on a refused one, in the order a launch tries them.
    An answer counts for five minutes, and a login that gave none is asked again after two."""
    now = time.time()
    if ready(now) or not sessions():
        return
    for number in _candidates({**offered, **login.logins()}, now):
        if now - _tried.get(number, 0.0) < TRY_AGAIN_S:
            continue
        _tried[number] = now
        if _answers(environ, number):
            _answered[number] = now
            return


def ready(now: float) -> bool:
    """Whether another login answered within the last five minutes and was not refused or failed since. The keeper pass
    writes the answers from its own thread, so this reads a copy."""
    answers = list(_answered.items())
    return any(now - at < ANSWER_S and not refused(number) and not login.failed(number) for number, at in answers)


def _sent(slug: str, name: str, since: float) -> list[str]:
    """His messages this session answered with the dead login line only: those typed from a minute before the line was
    first seen, and his last one when no turn after it ended before that."""
    start = since - BEFORE_S
    typed, answered = typed_time.last(slug, name), typed_time.answered(slug, name)
    if typed is not None and (answered is None or answered < typed or answered >= start * 1000):
        start = min(start, typed / 1000 - READ_S)
    return operator_words.since(name, start)


def _unsent(slug: str, pane_id: str) -> list[str]:
    """What he typed into the input line and never sent."""
    try:
        screen = herdr_host.styled(pane_id, dict(os.environ), READ_S)
    except (OSError, subprocess.TimeoutExpired, herdr_host.HerdrError):
        return []
    return [pane.typed_input(screen)] if operator_words.unsent(screen, slug) else []


def _waits(slug: str, agent: "AgentRecord", herdr: Any, since: float) -> tuple[bool, list[str]]:
    """Whether the session shows the dead login line, and the operator words that wait in it."""
    pane_id = agent.pane_id or herdr_host.agent_name(agent.name)
    silent = bool(pane.login_expired(agent.harness, herdr.pane_tail(pane_id, TAIL_LINES)))
    words = [*(_sent(slug, agent.name, since) if silent else []), *_unsent(slug, pane_id)]
    return silent, [redact(text, mode="strict") for text in words]


def step(
    redis: "StoreClient",
    hosted: Iterable[tuple[str, "AgentRecord"]],
    herdr: Any,
    now: float,
    episodes: Mapping[str, Mapping[str, float]],
) -> None:
    """One beat over ``hosted``: a fault for one session is named and leaves the others their beat."""
    found = sessions() if ready(now) else {}
    for slug, agent in hosted:
        number = found.get(agent.name)
        if number is None:
            continue
        try:
            if not login.failed(number):
                login.mark_failed(number)
            since = episodes.get(agent.name, {}).get("since", now)
            silent, words = _waits(slug, agent, herdr, since)
            reading = idle.RefusedLogin(slot=number, silent=silent, words=words, at=int(now * 1000))
            idle.refuse_login(redis, slug, agent.name, reading)
        except Exception as exc:
            print(FAILED.format(kind=type(exc).__name__, error=exc), file=sys.stderr)
