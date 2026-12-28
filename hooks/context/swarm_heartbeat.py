"""Activity heartbeat of a swarm agent's session, read by the swarm tick before it counts the agent idle."""

import hashlib
import json
import os
import re
import time
from collections.abc import Mapping
from typing import Any

from hooks.common import log
from hooks.context import master_coding
from hooks.context.scheduled_prompts import CHANNEL, NOTIFICATION
from scripts.swarm import idle, session_model, typed_time

PEER = ("Another Claude session sent a message:", "<cross-session-message ", "<agent-message ")
QUICK = ("Quick swarm nudge:", "Quick swarm room:")
_TYPED_AT: dict[str, int] = {}
STEADY, STEADY_TTL_S = "steady-work", 3600
STEADY_GAP_MS, NOTED_EVERY_MS, RESULTS_KEPT = 10 * 60_000, 60_000, 50
WORD, DIGIT = re.compile(r"\w+"), re.compile(r"\d")


def beat(state: str, environ: Any = None, redis: Any = None, now_ms: int | None = None, session: str = "") -> bool:
    env = os.environ if environ is None else environ
    slug, name = master_coding.bound(session, env)
    if not (slug and name):
        return False
    at = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    _keep_pane(slug, name, env)
    if state == idle.IDLE:
        typed_time.keep_answered(slug, name, at)
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    idle.beat(redis, slug, name, state, at)
    if state == idle.IDLE:
        idle.answered(redis, slug, name, typed_time.answered(slug, name) or at)
        from scripts.swarm.health import activity

        activity.end_turn(slug, name)
    typed_time.send(redis, slug, name)
    return True


def _keep_pane(slug: str, name: str, env: Mapping[str, str]) -> None:
    """Keep which pane of this machine the session of a master runs in, so its input line can be read there."""
    from hooks.context import account_sessions
    from scripts.swarm import naming
    from scripts.swarm.store import MASTER

    pane = env.get("HERDR_PANE_ID")
    if not pane or naming.lane_of(name) != MASTER:
        return
    try:
        typed_time.keep_pane(slug, name, account_sessions.agent_pid(), pane, env.get("HERDR_SOCKET_PATH", ""))
    except OSError as error:
        log("pane of a master not kept", {"agent": name, "error": str(error)})


def is_operator_prompt(prompt: str, slug: str) -> bool:
    """False for the prompts the swarm or another session puts into a pane: marked deliveries, inbox wakes, idle nudges, task notifications, channel items, cross session messages, texts of the quick tick."""
    from scripts.inbox.wake import NUDGE, WAKE_TEXT
    from scripts.swarm.delivery import MARK

    text = prompt.strip()
    return (
        bool(text)
        and text not in (WAKE_TEXT, NUDGE.format(slug=slug))
        and not text.startswith((NOTIFICATION, CHANNEL, MARK, *PEER, *QUICK))
    )


def keep_typed(
    prompt: str,
    environ: Any = None,
    now_ms: int | None = None,
    session: str = "",
    typed: bool | None = None,
) -> bool:
    """Keep the time of a prompt the operator typed on this machine, with no call to the store; False for any other.
    ``typed`` is what this function said of the same prompt before its session was recorded."""
    from hooks.context.operator_words import nobodys

    env = os.environ if environ is None else environ
    slug, name = master_coding.bound(session, env)
    if typed is None:
        typed = bool(slug and name) and is_operator_prompt(prompt, slug) and not nobodys(prompt, name, session)
    if not typed:
        return False
    at = _TYPED_AT[name] = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    try:
        typed_time.keep(slug, name, at)
    except OSError as error:
        log("typed time not kept", {"agent": name, "error": str(error)})
    return True


def heard(
    prompt: str,
    environ: Any = None,
    redis: Any = None,
    now_ms: int | None = None,
    session: str = "",
    typed: bool | None = None,
) -> bool:
    """Record a prompt the operator sent, so the inbox wake pass leaves the pane alone for its quiet window. ``typed``
    is what ``keep_typed`` said of this prompt before its session was recorded."""
    env = os.environ if environ is None else environ
    slug, name = master_coding.bound(session, env)
    if not (slug and name):
        return False
    at = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if typed:
        at = _TYPED_AT.get(name, at)
    kept = keep_typed(prompt, env, at, session, typed)
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    idle.begin_turn(redis, slug, name, at)
    if not kept:
        return False
    typed_time.send(redis, slug, name, at)
    return True


def report(model: str, effort: str = "", environ: Any = None, redis: Any = None, now_ms: int | None = None) -> bool:
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM"), env.get("AGENTIHOOKS_AGENT_NAME")
    if not (slug and name and model):
        return False
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    session_model.put(redis, slug, name, model, effort, time.time_ns() // 1_000_000 if now_ms is None else now_ms)
    return True


def follow_limit(session_id: str, environ: Any = None, redis: Any = None) -> bool:
    """Bring the compact limit a running session is held to in line with its swarm's setting, on every host. A quick
    swarm and a removed one have no setting, so their sessions keep the limit they have."""
    from hooks.context import context_recycle

    env = os.environ if environ is None else environ
    slug = context_recycle.pinned_slug(env, session_id)
    if not slug:
        return False
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    from scripts.swarm.store import RedisStore, SwarmError

    try:
        configured = RedisStore(redis).config(slug).compact_limit
    except SwarmError:
        return False
    context_recycle.follow_limit(session_id, slug, configured)
    return True


def outcome(payload: dict[str, Any], environ: Any = None, redis: Any = None, now_ms: int | None = None) -> bool:
    """Record a push or an opened pull request as the pinned worker's outcome, on every harness."""
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM"), env.get("AGENTIHOOKS_AGENT_NAME")
    if not (slug and name):
        return False
    from scripts.gates.progress import Progress, outcome_of
    from scripts.swarm import pr_wait

    command = (payload.get("tool_input") or {}).get("command") if payload.get("tool_name") == "Bash" else None
    kind = outcome_of(command)
    if not (kind or (env.get("AGENTIHOOKS_SWARM_TASK") and pr_wait.triggered(command))):
        return False
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    if kind:
        Progress(redis, slug).outcome(name, kind, now_ms)
    push_mark(payload, env, redis, now_ms)
    return bool(kind)


def push_mark(payload: dict[str, Any], environ: Any = None, redis: Any = None, now_ms: int | None = None) -> bool:
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM"), env.get("AGENTIHOOKS_AGENT_NAME")
    command = (payload.get("tool_input") or {}).get("command") if payload.get("tool_name") == "Bash" else None
    from scripts.swarm import pr_wait

    if not (slug and name and env.get("AGENTIHOOKS_SWARM_TASK") and pr_wait.triggered(command)):
        return False
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    cwd = payload.get("cwd") or "."
    repo, branch = pr_wait.pushed_where(command, cwd)
    if not (repo or branch) and (pr_wait.read(redis, slug, name) or {}).get("pushed_head"):
        return True
    at = int(time.time() * 1000) if now_ms is None else now_ms
    pr_wait.mark(redis, slug, name, at, repo, branch, pr_wait.pushed_head(command, cwd))
    return True


def _result_print(payload: dict[str, Any]) -> str:
    """What a tool call and its result are known by, empty with no result. The words that hold a digit are left out of
    the result, so a clock, a count or an id in a repeated answer makes it no new one."""
    answer = payload.get("tool_response") or payload.get("tool_output")
    if not answer:
        return ""
    given: dict[str, Any] = {k: v for k, v in (payload.get("tool_input") or {}).items() if k != "description"}
    words: list[str] = WORD.findall(json.dumps(answer, sort_keys=True, default=str))
    told = " ".join(word for word in words if not DIGIT.search(word))
    asked = json.dumps([payload.get("tool_name"), given], sort_keys=True, default=str)
    return hashlib.sha256(f"{asked}\n{told}".encode()).hexdigest()[:16]


def _steady(kept: dict[str, Any], found: str, at: int) -> bool:
    """Whether this result is new, follows another new one closely and is due on the progress mark."""
    if found in kept.get("seen", []):
        return False
    before, noted = kept.get("at", 0), kept.get("noted", 0)
    kept.update(seen=[*kept.get("seen", []), found][-RESULTS_KEPT:], at=at)
    if at - before > STEADY_GAP_MS or at - noted < NOTED_EVERY_MS:
        return False
    kept["noted"] = at
    return True


def worked(payload: dict[str, Any], environ: Any = None, redis: Any = None, now_ms: int | None = None) -> bool:
    """Record on the progress mark of a worker that its tool calls keep bringing new results."""
    env = os.environ if environ is None else environ
    slug, name = env.get("AGENTIHOOKS_SWARM"), env.get("AGENTIHOOKS_AGENT_NAME")
    if not (slug and name and env.get("AGENTIHOOKS_SWARM_TASK")):
        return False
    from hooks import state_file
    from scripts.gates import quiet
    from scripts.gates.base import Call
    from scripts.gates.progress import Progress

    found = _result_print(payload)
    if not found or quiet.allowed(Call.from_payload(payload)):
        return False
    at = int(time.time() * 1000) if now_ms is None else now_ms
    due: list[bool] = []
    state_file.update(STEADY, f"{slug}/{name}", STEADY_TTL_S, lambda kept: due.append(_steady(kept, found, at)))
    if not any(due):
        return False
    if redis is None:
        from scripts.swarm.hook_redis import client

        redis = client(env)
    Progress(redis, slug).worked(name, at)
    return True
