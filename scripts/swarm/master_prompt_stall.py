"""A master pane showing a Claude login limit: the tick recycles it in its seat at once, so its relaunch takes another
stored login, and raises one alert when no stored master login is left."""

import os
from typing import Any

from scripts import master_claude_login
from scripts.inbox import wake
from scripts.swarm import affinity, idle, master_retire, master_stall
from scripts.swarm.delivery import READY
from scripts.swarm.health.findings import MINUTE_MS
from scripts.swarm.pane import login_limit
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger_alerts

TAIL_LINES = 40
DAY_S = 86_400
RESET_MINUTES = 15
HELD = "held on "
RESUMED = "the master left the prompt"
LOGIN_LIMITED = "showed a Claude login that reached its time limit"
LOGIN_RECYCLE_KEY = "master-login-recycle"
LOGIN_RECYCLED = "the swarm recycled the master on a Claude login limit"
LOGIN_ALERT_KEY = "master-login-alert"
LOGIN_ALERT_SOURCE = ledger_alerts.SEAT
LOGIN_ALERT = (
    "The master hit the Claude login limit again and no stored master login is left that passes its check; "
    "add a master login slot with agentihooks claude login --master so the master can run."
)
LOGIN_RECOVERY = """## Intent
Continue as the master of {slug}; {name} {limited} and the swarm recycled it so the relaunch takes another stored login.

## Done
unknown: {name} could not run a turn once its login hit the limit and left no handoff document.

## Stopped at
unknown: {name} answered every turn with the login error and never reported its last step.

## Decisions and promises
unknown: none recorded outside the ledger and the master inbox.

## Next
Answer the open items in the master inbox first, then re-read the ledger and continue as master.

## Read first
- inbox:master

<!-- handoff complete -->
"""


def _recycled_lately(store: Any, slug: str, now_ms: int) -> bool:
    last = store.redis.get(store.key(slug, LOGIN_RECYCLE_KEY))
    return last is not None and now_ms - int(last) < RESET_MINUTES * MINUTE_MS


def _prompted(store: Any, slug: str, master: AgentRecord, now_ms: int) -> bool:
    last = idle.last_prompt(store.redis, slug, master.name)
    return last is not None and now_ms - last < wake.quiet_ms(os.environ)


def login_limited(slug: str, store: Any, runtime: Any, master: AgentRecord, now_ms: int) -> str:
    """The Claude login error a live master pane that ended its turn shows, or empty while the operator is at the pane."""
    observed = runtime.observe(master)
    if observed.state not in READY or observed.typed or _prompted(store, slug, master, now_ms):
        return ""
    try:
        tail = runtime.pane_tail(master.pane_id, TAIL_LINES)
    except Exception:
        return ""
    return login_limit(master.harness, tail)


def _recycle_login(slug: str, store: Any, ledger: Any, master: AgentRecord, key: str, now_ms: int) -> list[str]:
    master_retire.forget(store, slug, master.name, LOGIN_RECYCLED)
    master_claude_login.mark_held_failed(master.name)
    text = LOGIN_RECOVERY.format(slug=slug, name=master.name, limited=LOGIN_LIMITED)
    master_stall.recycle(slug, store, ledger, master, text, now_ms, master_stall.STALLED)
    store.redis.delete(key)
    stamp = store.key(slug, LOGIN_RECYCLE_KEY)
    repeat = store.redis.get(stamp) is not None
    store.redis.set(stamp, now_ms, ex=DAY_S)
    return [
        f"recycled master {master.name} in its seat: {LOGIN_LIMITED}",
        *_alert_spent(slug, store, ledger, repeat, now_ms),
    ]


def _alert_spent(slug: str, store: Any, ledger: Any, repeat: bool, now_ms: int) -> list[str]:
    if not repeat or master_claude_login.spare():
        return []
    if not store.redis.set(store.key(slug, LOGIN_ALERT_KEY), now_ms, nx=True, ex=DAY_S):
        return []
    ledger.raise_alert(slug, LOGIN_ALERT_SOURCE, LOGIN_ALERT)
    return [f"raised the master login alert: {LOGIN_ALERT}"]


def _clear(store: Any, slug: str, master: AgentRecord, key: str) -> None:
    """Drop the prompt mark and release a hold the removed prompt reset left on the master."""
    store.redis.delete(key)
    if master_retire.reason(store, slug, master.name).startswith(HELD):
        master_retire.forget(store, slug, master.name, RESUMED)


def run(slug: str, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: int) -> list[str]:
    """Recycle the live master when its pane shows a Claude login limit, at most once per fifteen minutes."""
    master = affinity.live_master(store, slug)
    if master is None or config.state in {"stopping", "stopped"}:
        return []
    key = store.key(slug, "master-prompt-stall", master.name)
    live = master.name in runtime.live_names()
    if live and not _recycled_lately(store, slug, now_ms) and login_limited(slug, store, runtime, master, now_ms):
        return _recycle_login(slug, store, ledger, master, key, now_ms)
    _clear(store, slug, master, key)
    return []
