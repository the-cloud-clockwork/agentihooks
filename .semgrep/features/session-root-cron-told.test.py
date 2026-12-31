from typing import Any

from hooks.context import conditions, master_question, quick_root_cron, session_crons
from scripts.quick import root_cron


# ok: feature-session-root-cron-told
def keep_going(payload: dict[str, Any]) -> None: ...


def _quick_root_cron_start(payload: dict[str, Any]) -> None: ...


def _quick_root_cron_fired(payload: dict[str, Any]) -> None: ...


def _stop_block_for(payload: dict) -> str | None:
    return conditions.stop_block(payload) or master_question.stop(payload) or quick_root_cron.stop(payload) or None


class Removed:
    # ruleid: feature-session-root-cron-told
    def _stop_block_for(payload: dict) -> str | None:
        return conditions.stop_block(payload) or master_question.stop(payload) or None


class Unread:
    # ruleid: feature-session-root-cron-told
    def _stop_block_for(payload: dict) -> str | None:
        quick_root_cron.stop(payload)
        return conditions.stop_block(payload) or master_question.stop(payload) or None


# ok: feature-session-root-cron-told
def on_session_start(payload: dict[str, Any]) -> None:
    master_question.start(payload)
    _quick_root_cron_start(payload)
    keep_going(payload)


class Silent:
    # ruleid: feature-session-root-cron-told
    def on_session_start(payload: dict[str, Any]) -> None:
        master_question.start(payload)
        keep_going(payload)


class OtherMoment:
    # ruleid: feature-session-root-cron-told
    def on_session_start(payload: dict[str, Any]) -> None:
        _quick_root_cron_fired(payload)


# ok: feature-session-root-cron-told
def told(found: Any, now: float | None = None) -> str:
    if found is None:
        return ""
    held = session_crons.held(root_cron.named, now)
    return "" if held else "set it"


class Guessed:
    # ruleid: feature-session-root-cron-told
    def told(found: Any, now: float | None = None) -> str:
        return "" if found.seat.session_id else "set it"


class OtherName:
    # ruleid: feature-session-root-cron-told
    def told(found: Any, now: float | None = None) -> str:
        held = session_crons.held(lambda job: True, now)
        return "" if held else "set it"
