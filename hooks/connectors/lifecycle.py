"""What the hooks call: each event of a session handed to the connectors its profile home names.

Nothing here raises and nothing here prints but the text of a connector. A home that names no connector says nothing,
and its hooks do not even load the host.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from hooks.common import inject_context, log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors.settings import settings
from hooks.targets import current_target

if TYPE_CHECKING:
    from hooks.connectors.host import Caller, Said, Text


def _guarded(moment: str, session: str, cwd: str, step: Callable[[Caller], list[Text]]) -> list[Text]:
    """The step's blocks, none for a home without connectors or when the files of the session cannot be used."""
    from hooks.context.doctrine_triggers import session_home

    home = session_home()
    if not session or not settings(home):
        return []
    from hooks.connectors.host import Caller

    try:
        return step(Caller(home, session, cwd, current_target()))
    except (OSError, ValueError) as exc:
        log("connectors skipped", {"event": moment, "session_id": session, "detail": str(exc)})
        return []


def _inject(texts: list[Text]) -> None:
    for kind, text in texts:
        inject_context(text, also_log=False, skip_compression=True, kind=kind)


def _counted(caller: Caller, said: Said, purpose: str) -> list[Text]:
    """What the connectors said, after what the brain among them said is counted as one delivery."""
    from hooks.connectors import brain

    if brain.NAME in said.told or brain.NAME in said.faults:
        from hooks.observability import consultation

        told = said.told.get(brain.NAME)
        consultation.connector(caller.session, None if told is None else "\n\n".join(told), purpose)
    return said.texts


def active() -> bool:
    from hooks.context.doctrine_triggers import session_home

    return bool(settings(session_home()))


def _remember_route(session: str) -> None:
    from hooks.context import brain_routes

    try:
        brain_routes.remember(os.environ, session)
    except (OSError, ValueError) as exc:
        log("brain route not kept", {"session_id": session, "detail": str(exc)})


def start(session: str, cwd: str) -> None:
    """A session or a helper begins, is resumed or comes back from a compaction."""
    _remember_route(session)

    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import contract, host

        host.begin(caller)
        return _counted(caller, host.ask(caller, contract.START, list(settings(caller.home))), "task_transition")

    _inject(_guarded("start", session, cwd, step))


def prompt(payload: dict[str, Any], session: str) -> None:
    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import contract, host

        return host.ask(caller, contract.PROMPT, list(settings(caller.home)), str(payload.get("prompt", ""))).texts

    _inject(_guarded("prompt", session, str(payload.get("cwd", "")), step))


def tool_call(payload: dict[str, Any], session: str) -> list[Text]:
    """Count one tool call of the session or of the helper that made it; what the connectors due now say."""

    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import contract, host

        return _counted(caller, host.ask(caller, contract.REFRESH, host.due(caller)), "refresh")

    speaker = str(payload.get("agent_id") or session)
    return _guarded("refresh", speaker, str(payload.get("cwd", "")), step)


def after_tool(payload: dict[str, Any], session: str) -> None:
    """The same for a harness that takes no text before a tool runs."""
    _inject(tool_call(payload, session))


def compact(session: str, cwd: str) -> None:
    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import host

        host.compact(caller)
        return []

    _guarded("compact", session, cwd, step)


def stop(session: str, cwd: str, transcript: str, message: str) -> None:
    """A turn of the session or of a helper ended, leaving a transcript, last words or both."""

    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import host

        host.stop(caller, transcript, message)
        return []

    if transcript or message:
        _guarded("stop", session, cwd, step)


def end(session: str) -> None:
    def step(caller: Caller) -> list[Text]:
        from hooks.connectors import host

        host.forget(caller)
        return []

    _guarded("end", session, "", step)
