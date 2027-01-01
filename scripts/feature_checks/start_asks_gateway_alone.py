"""Live check that a start never waits for a command line: both questions of a start, asked of the installed code with a
stand in gateway that hangs or refuses and a home of its own."""

import os
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request

ALLOWED_S = 2.7
TASK: dict[str, Any] = {"id": "probe", "title": "Repair the count", "ledger_intent": {"phases": []}}
LANE = {"model": "auto", "effort": "auto"}


def _start(gateway: Callable[..., Any]) -> tuple[float, list[object], dict[str, dict[str, Any]], bool]:
    """The seconds both questions took, the command lines started, the counted rules and whether the gateway is marked
    down for other purposes."""
    from hooks.classifier import decide, decision_log
    from scripts.swarm import model_pick, profile_choice

    commands: list[object] = []

    def command(*args: object, **options: object) -> None:
        commands.append(args)
        raise FileNotFoundError

    settings = {"URL": "https://gateway.invalid", "LITELLM_KEY": "stand-in", "MODELS": "", "TIMEOUT_S": "5"}
    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.api.urlopen", gateway),
        patch("hooks.classifier.fallbacks.subprocess.run", command),
        patch.object(profile_choice, "decide", decide),
        patch.object(model_pick, "decide", decide),
        patch.dict(os.environ, {f"AGENTIHOOKS_CLASSIFIER_{name}": value for name, value in settings.items()}),
    ):
        started = time.monotonic()
        profile_choice.classify("probe", TASK, {})
        model_pick.pick("claude", LANE, TASK, {})
        spent = time.monotonic() - started
        marked = (Path(folder) / "classifier" / "api-down").exists()
        return spent, commands, decision_log.stats().get("rule_starts", {}), marked


def _ruled(starts: dict[str, dict[str, Any]], reason: str) -> bool:
    return set(starts) == {"profile-pick", "model-pick"} and all(
        row["count"] == 1 and all(reason in text for text in row["reasons"]) for row in starts.values()
    )


def holds() -> bool:
    """Whether a gateway that hangs or refuses costs a start two seconds at most, starts no command line and is counted,
    and whether only the refusal marks the gateway down for others."""
    released = Event()

    def hang(request: Request, timeout: float | None = None) -> None:
        released.wait(10)
        raise TimeoutError

    def refuse(request: Request, timeout: float | None = None) -> None:
        raise URLError(ConnectionRefusedError())

    try:
        spent, commands, starts, marked = _start(hang)
    finally:
        released.set()
    if spent > ALLOWED_S or commands or marked or not _ruled(starts, "timeout"):
        return False
    spent, commands, starts, marked = _start(refuse)
    return spent < ALLOWED_S and not commands and marked and _ruled(starts, "connection error")
