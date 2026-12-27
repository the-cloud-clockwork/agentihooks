import json
import os
import signal
from collections.abc import Callable
from contextlib import suppress
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from threading import Thread
from time import monotonic, sleep, time
from typing import Any, cast

from hooks import common
from hooks.context.account_sessions import agent_pid
from scripts.events.bus import Bus, OpensOneStore, StateStore, calls_within
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.events.tls_first import opened
from scripts.swarm.naming import lane_of

VARIABLE = "AGENTIHOOKS_CLAIM_FENCE"
SWARM = "AGENTIHOOKS_SWARM"
CLAIMS = "spoke-work"
READ_S = 0.5
ATTEMPTS = 3
DELAY = 0.2
BOUND = 1.0
CACHE_SECONDS = 5.0
CLAIM_LANES = ("eng", "ci", "review", "plan")
REVOKED = "Claim ownership of {name} changed; this agent is ending."


def terminate(pid: int) -> None:
    if pid > 1 and pid != os.getpid():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def report(raw: str, refusal: str) -> None:
    """Log a refused claim read, once per claim generation."""
    path = marker(raw).with_suffix(".refused")
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
        cast(Any, common).log("claim fence read refused", {"swarm": os.environ.get(SWARM), "refusal": refusal})


def claims(bus: Bus, swarm: str) -> StateStore:
    """The claims of ``swarm``, opened alone where the bus can, since the read has READ_S for all its requests."""
    return bus.swarm_state(swarm, CLAIMS) if isinstance(bus, OpensOneStore) else bus.for_swarm(swarm).state(CLAIMS)


def owned(raw: str) -> bool | None:
    """Return whether the pinned claim is still held, or None when the bus read fails."""
    try:
        claim = json.loads(raw)
        bus = opened(BusConfig.from_environ(), open_bus)
        try:
            with calls_within(READ_S):
                entry = claims(bus, os.environ[SWARM]).get(claim["key"])
            current = json.loads(entry.value) if entry else {}
            revision = current.get("claim_revision", entry.revision if entry else None)
            return current.get("state") in ("launching", "started") and revision == claim["revision"]
        except Exception as error:
            refused: Callable[[], str] = getattr(bus, "refused", str)
            if refusal := str(error) if isinstance(error, PermissionError) else refused():
                report(raw, refusal)
            raise
        finally:
            bus.close()
    except Exception:
        return None


def read(raw: str, deadline: float, answers: list[bool]) -> None:
    """Retry the claim read until it answers, the attempts run out or the deadline passes."""
    for attempt in range(ATTEMPTS):
        if attempt:
            sleep(DELAY)
        if monotonic() >= deadline:
            return
        held = owned(raw)
        if held is not None:
            answers.append(held)
            return


def bounded(raw: str) -> bool | None:
    """Return the claim read's answer within BOUND seconds, or None when it fails or runs late."""
    answers: list[bool] = []
    worker = Thread(target=read, args=(raw, monotonic() + BOUND, answers), daemon=True)
    worker.start()
    worker.join(BOUND)
    return answers[0] if answers else None


def marker(raw: str) -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "claim-fence" / sha256(raw.encode()).hexdigest()


def fresh(raw: str) -> bool:
    """Return whether this claim generation was seen held within the last CACHE_SECONDS."""
    try:
        return 0 <= time() - marker(raw).stat().st_mtime < CACHE_SECONDS
    except OSError:
        return False


def remember(raw: str) -> None:
    """Record that this claim generation was seen held."""
    path = marker(raw)
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def count(payload: dict[str, Any]) -> None:
    """Leave one row in the swarm's gate log for a check that got no answer; one that fails costs the row, never the
    hook's other guards."""
    with suppress(Exception):
        from scripts.gates.base import Who

        log: Any = import_module("scripts.gates.log")
        who = Who(name=os.environ.get("AGENTIHOOKS_AGENT_NAME", ""), task=os.environ.get("AGENTIHOOKS_SWARM_TASK", ""))
        reason = f"no answer at {payload.get('hook_event_name')}, so the call passed"
        row = log.Row.of("claim-fence", "count", who, payload.get("tool_name") or "", reason)
        log.append(os.environ[SWARM], row)


def check(payload: dict[str, Any]) -> str | None:
    raw = os.environ.get(VARIABLE)
    if not raw or not os.environ.get(SWARM) or payload.get("hook_event_name") == "SessionEnd":
        return None
    name = os.environ.get("AGENTIHOOKS_AGENT_NAME", "")
    if lane_of(name) not in CLAIM_LANES or fresh(raw):
        return None
    held = bounded(raw)
    if held:
        remember(raw)
    elif held is None:
        count(payload)
    if held is not False:
        return None
    terminate(agent_pid())
    return REVOKED.format(name=json.loads(raw).get("name") or name)


def enforce(payload: dict[str, Any]) -> None:
    from hooks.hook_manager import BlockAction

    message = check(payload)
    if message:
        raise BlockAction(message)
