import os
from collections.abc import Mapping, MutableMapping

from hooks.context import drain_order, quota_refresh, worker_mode
from hooks.targets import is_codex_memory_thread
from scripts.inbox import cron_text
from scripts.inbox.seen import claim
from scripts.inbox.store import InboxError, InboxStore, Item, now_ms
from scripts.inbox.store import connect as open_inbox
from scripts.swarm import seat_fence

CLOSE_HINT = "done|handoff <address>|blocked <what>|cancel [why]"


def pending_context(session_id: str, environ: Mapping[str, str] | None = None, cwd: str = "") -> str:
    if worker_mode.active(environ) or (cwd and is_codex_memory_thread(cwd)):
        return ""
    started = now_ms()
    receiver = _receiver(session_id, environ)
    if receiver is None:
        return ""
    me, store = receiver
    if replaced := seat_fence.refusal(store.redis, me):
        return replaced
    quota_refresh.shown(session_id, store.confirm_shown(me, started))
    claimed = claim(store, me)
    held = store.unsettled(me, now_ms())
    order, covered = drain_order.given(session_id, [*held, *claimed], environ)
    messages = [order] if order else []
    messages += [_render(cron_text.shown(store, item)) for item in claimed if item.id not in covered]
    if reminder := _settlement_context(store, me, held, started, os.environ if environ is None else environ):
        messages.append(reminder)
    return "\n\n".join(messages)


def confirm_shown(session_id: str, environ: Mapping[str, str] | None = None) -> None:
    if worker_mode.active(environ):
        return
    started = now_ms()
    receiver = _receiver(session_id, environ)
    if receiver is not None:
        me, store = receiver
        quota_refresh.shown(session_id, store.confirm_shown(me, started))


def forget_cron_texts(session_id: str, environ: Mapping[str, str] | None = None) -> None:
    if worker_mode.active(environ):
        return
    receiver = _receiver(session_id, environ)
    if receiver is not None:
        cron_text.forget(receiver[1])


def identity(environ: Mapping[str, str]) -> str:
    """The session's name; the message command, which loads far more, is asked only where the environment holds none."""
    if name := environ.get("AGENTIHOOKS_AGENT_NAME"):
        return name
    from scripts.inbox import cli

    return cli.identity(environ)


def _receiver(session_id, environ):
    env = dict(os.environ if environ is None else environ)
    env["CLAUDE_CODE_SESSION_ID"] = env.get("CLAUDE_CODE_SESSION_ID") or session_id
    try:
        store = connect(env)
        store.session_id = session_id
        return identity(env), store
    except InboxError:
        return None


def connect(environ: MutableMapping[str, str]) -> InboxStore:
    """Open the inbox on this hook process's shared short timeout Redis client."""
    from scripts.swarm.hook_redis import client

    return open_inbox(environ, client)


def _render(item):
    instruction = (
        "Information only; closes on read or confirmed receipt."
        if item.fyi
        else f"Answer it: agentihooks msg reply {item.id} <text>, or close it: agentihooks msg close {item.id} {CLOSE_HINT}"
    )
    return f"=== INBOX: message {item.id} from {item.sender} ===\n{item.text}\n{instruction}"


def _settlement_context(store: InboxStore, me: str, held: list[Item], started: int, environ: Mapping[str, str]) -> str:
    if not held:
        return ""
    from scripts.inbox.wake import window_ms

    window = window_ms(environ)
    items = [item for item in held if item.updated_at <= started - window]
    if not items:
        return ""
    key = store.key("settlement-reminder", store.names.resolve(me))
    if not store.redis.set(key, "shown", nx=True, px=window):
        return ""
    return (
        "=== INBOX: awaiting explicit settlement ===\n"
        f"Confirmed or read work items: {', '.join(item.id for item in items)}.\n"
        "After handling each item, use agentihooks msg reply <id> <text> or "
        "agentihooks msg close <id> done <outcome> to name where the work went. "
        "Keep unresolved work and proof checks open; receipt alone does not settle work."
    )
