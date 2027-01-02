from __future__ import annotations

import json
import os
import re
import shlex
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.codex_session.binding import TransportRecord
from scripts.swarm import hash_pages, session_model
from scripts.swarm.health.findings import Finding
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

if TYPE_CHECKING:
    from scripts.terminate_agent import Session

EVENTS = (
    "SessionStart",
    "SessionEnd",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PermissionRequest",
)
LAUNCH_KEYS = ("profile", "harness", "model", "effort")
RECORDED = (*LAUNCH_KEYS, "account")
OBSERVED = ("model", "effort")


def lifecycle_command(command: str) -> bool:
    words = shlex.split(command)
    if words[:1] == ["cd"]:
        if len(words) < 4 or words[2] != "&&" or not Path(words[1]).is_dir():
            return False
        words = words[3:]
    if words[:1] == ["exec"]:
        words = words[1:]
    if not words:
        return False
    program = Path(words[0]).name
    if program in {"bash", "sh"}:
        words = words[1:]
        return bool(words) and Path(words[0]).name == "agentihooks-hook.sh" and Path(words[0]).is_file()
    if program == "agentihooks-hook.sh":
        return Path(words[0]).is_file() and os.access(words[0], os.X_OK)
    return bool(re.fullmatch(r"python(?:\d(?:\.\d+)*)?", program)) and words[1:3] == ["-m", "hooks"]


def hooks(home: Path, harness: str) -> bool:
    try:
        path = home / ("hooks.json" if harness == "codex" else "settings.json")
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or data.get("disableAllHooks"):
            return False
        if harness == "codex":
            config = tomllib.loads((home / "config.toml").read_text())
            if config["features"]["hooks"] is not True:
                return False
        registered = data["hooks"]
        return all(
            any(
                hook["type"] == "command" and lifecycle_command(hook["command"])
                for group in registered[event]
                for hook in group["hooks"]
            )
            for event in EVENTS
        )
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return False


def read(agent: AgentRecord, pid: int, proc: Path = Path("/proc")) -> dict:
    from scripts import master_claude_login
    from scripts.profiles import binding
    from scripts.select_profile import _native_options
    from scripts.swarm import launch_model

    try:
        found, harness, env, account = binding.process(proc, pid)
        argv = (proc / str(found) / "cmdline").read_bytes().decode(errors="replace").split("\0")
        model, effort, _ = _native_options(harness, argv[1:])
        home = env.get(binding.HOMES[harness])
        config = launch_model.configured(harness, Path(home)) if home else {}
        override = launch_model.overridden(argv[1:]) if harness == "codex" else {}
        model = model or override.get("model") or config.get("model", "")
        effort = effort or config.get("effort", "")
        return {
            "harness": harness,
            "home": str(Path(home).resolve()) if home else "",
            "profile": env.get("AGENTIHOOKS_PROFILE", ""),
            "model": model,
            "effort": effort,
            "account": account,
            "hooks": bool(home) and hooks(Path(home), harness),
            "chain": master_claude_login.rendered_chain(Path(home), agent.name) if home else [],
            "overlays": master_claude_login.rendered_overlays(Path(home), agent.name) if home else [],
        }
    except (OSError, ValueError, StopIteration):
        return {"process": False}


def managed(agent: AgentRecord) -> bool:
    from scripts.swarm.store import APP_SERVER_TRANSPORT

    return agent.runtime_backend == "local" and getattr(agent, "transport", None) == APP_SERVER_TRANSPORT


def transport(store: RedisStore, agent: AgentRecord) -> TransportRecord | None:
    from scripts.codex_session.binding import BindingStore

    slug = store.names.slug_of(agent.name)
    current = store.execution_occupants(slug).get(agent.seat)
    if current is None or current.execution_id != agent.execution_id:
        return None
    record = BindingStore(store).get(slug, agent.execution_id)
    if record is None or (record.execution_generation, record.agent_name, record.seat) != (
        agent.generation,
        agent.name,
        agent.seat,
    ):
        return None
    return record


def transports(store: Any, agents: list[AgentRecord]) -> dict[str, TransportRecord | None]:
    """Each agent's transport record as ``transport`` answers it, read with one name read for every agent, then one
    occupants read and one record read per swarm."""
    from scripts.codex_session.binding import RECORDS, decode

    found: dict[str, TransportRecord | None] = {agent.name: None for agent in agents}
    slugs: dict[str, str] = store.names.slugs_of(list(found)) if agents else {}
    for slug in dict.fromkeys(slugs.values()):
        occupants: dict[str, AgentRecord] = store.execution_occupants(slug)
        held = [agent for agent in agents if slugs[agent.name] == slug and _occupies(occupants, agent)]
        ids = [agent.execution_id for agent in held]
        rows: list[str | None] = store.redis.hmget(store.key(slug, RECORDS), ids) if held else []
        for agent, raw in zip(held, rows):
            record = decode(raw) if raw else None
            found[agent.name] = record if record is not None and _carries(record, agent) else None
    return found


def _occupies(occupants: dict[str, AgentRecord], agent: AgentRecord) -> bool:
    current = occupants.get(agent.seat)
    return current is not None and current.execution_id == agent.execution_id


def _carries(record: TransportRecord, agent: AgentRecord) -> bool:
    return (record.execution_generation, record.agent_name, record.seat) == (agent.generation, agent.name, agent.seat)


def server_alive(record: TransportRecord | None) -> bool | None:
    import socket

    from scripts.codex_session import supervisor
    from scripts.codex_session.binding import EXITED, FAILED

    if record is None:
        return None
    if record.state in {EXITED, FAILED}:
        return False
    if record.host_id and record.host_id != socket.gethostname():
        return None
    if not record.server_pid or not record.server_start_identity:
        return None
    return supervisor.owns(record, supervisor.start_time)


def settle(store: RedisStore, agent: AgentRecord, record: TransportRecord | None) -> TransportRecord | None:
    """A live record on this host whose server is proven dead moves to failed, freeing its account slot."""
    import socket

    from scripts.codex_session.binding import EXITED, FAILED, BindingStore

    if record is None or record.state in {EXITED, FAILED} or record.host_id != socket.gethostname():
        return record
    if server_alive(record) is not False:
        return record
    return BindingStore(store).settle_dead(store.names.slug_of(agent.name), record)


def observe_managed(record: TransportRecord | None) -> PaneObservation:
    from scripts.codex_session import protocol
    from scripts.codex_session.supervisor import UNIX

    alive = server_alive(record)
    if alive is False:
        return PaneObservation("dead")
    if alive is None or not record.thread_id:
        return PaneObservation("unknown")
    try:
        connection, _ = protocol.connect(record.endpoint_ref.removeprefix(UNIX), 1.0)
        try:
            thread = protocol.read_thread(connection, record.thread_id)
        finally:
            connection.close()
    except (OSError, TimeoutError, protocol.ProtocolError):
        return PaneObservation("unknown")
    if thread.get("id") != record.thread_id:
        return PaneObservation("unknown")
    turns = thread.get("turns") or [{}]
    if record.pending_request:
        return PaneObservation("waiting")
    return PaneObservation("working" if turns[-1].get("status") == "inProgress" else "idle")


def launched(agent: AgentRecord) -> dict[str, Any]:
    """The record's validation, with the home its launch report validated while the record still holds it pending."""
    from scripts.profiles import binding

    validation = dict[str, Any](agent.profile_decision.get("validation", {}))
    if validation.get("home") or not validation.get("report"):
        return validation
    account = str(validation.get("account") or "")
    try:
        confirmed = dict[str, Any](binding.confirm(Path(validation["report"]), agent.profile, agent.harness, account))
    except (OSError, ValueError, TypeError, KeyError):
        return validation
    return {**validation, "home": confirmed.get("home")}


def assignment(agent: AgentRecord) -> dict:
    validated = launched(agent)
    home = validated.get("home") or str(Path.home() / ".agentihooks" / "profiles" / agent.profile / agent.harness)
    return {
        "harness": agent.harness,
        "home": str(Path(home).resolve()),
        "profile": agent.profile,
        "model": validated.get("model") or agent.model,
        "effort": validated.get("effort") or agent.effort,
        "account": agent.account,
    }


def relaunch_assignment(agent: AgentRecord, task: dict, config: SwarmConfig) -> dict:
    from scripts.swarm.templates import DEFAULT_PROFILES

    saved = {
        **assignment(agent),
        "seat": agent.seat,
        "overlays": agent.overlays,
        "bundle_revision": agent.profile_decision.get("bundle_revision", ""),
    }
    if not saved["profile"]:
        saved["profile"] = (
            task.get("profile") or config.lanes.get(agent.lane, {}).get("profile") or DEFAULT_PROFILES[agent.lane]
        )
    return saved


def complete(saved: dict | None) -> dict:
    return saved if saved and all(saved.get(key) for key in LAUNCH_KEYS) else {}


def fill(agent: AgentRecord, facts: dict) -> AgentRecord:
    if agent.harness:
        return agent
    found = {key: facts[key] for key in RECORDED if not getattr(agent, key) and facts.get(key)}
    return replace(agent, **found) if found else agent


def bound_session(agent: AgentRecord, sessions: list[Session]) -> Session | None:
    named = {s.process.pid: s for s in sessions if s.name == agent.name}
    validated = agent.profile_decision.get("validation", {}).get("pid")
    conversation = [s for s in named.values() if agent.conversation_id and s.session_id == agent.conversation_id]
    if validated:
        resumed = [s for s in conversation if s.status == "alive"]
        return named.get(validated) or min(resumed, key=lambda s: s.process.start_time, default=None)
    if conversation:
        return conversation[0]
    registered = [s for s in named.values() if s.status != "unregistered" and s.target == agent.harness]
    return min(registered or named.values(), key=lambda s: s.process.start_time, default=None)


def hosted_home(store: RedisStore, agent: AgentRecord) -> AgentRecord:
    """Record the home a hive agent's join report names as its validated home when the launch recorded none."""
    from scripts.hive import join_report, reports

    validation = agent.profile_decision.get("validation", {})
    if validation.get("home") or not reports.host(agent):
        return agent
    home = join_report.read(store.redis, agent).get("context", {}).get("home")
    if not home:
        return agent
    return replace(agent, profile_decision={**agent.profile_decision, "validation": {**validation, "home": home}})


def _unheld(agent: AgentRecord) -> list[str]:
    from scripts.hive import reports

    elsewhere = bool(reports.host(agent) or reports.admitted(agent))
    homeless = not launched(agent).get("home") and (not (agent.profile and agent.harness) or elsewhere)
    return [field for field, value in assignment(agent).items() if not value or (field == "home" and homeless)]


def unknown(agent: AgentRecord, facts: dict) -> list[str]:
    return [field for field in _unheld(agent) if field in RECORDED and facts.get(field)]


def unobserved(agent: AgentRecord, facts: dict) -> dict:
    expected = assignment(agent)
    return {field: expected[field] for field in OBSERVED if expected[field] and not facts.get(field)}


def compare(agent: AgentRecord, facts: dict) -> dict:
    if "process" in facts and facts["process"] is None:
        return {}
    if facts.get("process") is False:
        return {"process": {"expected": True, "actual": False}}
    expected: dict[str, object] = {**assignment(agent), "hooks": True}
    observed: dict[str, object] = facts
    missing = [*_unheld(agent), *unobserved(agent, facts)]
    return {
        field: {"expected": value, "actual": observed.get(field)}
        for field, value in expected.items()
        if field not in missing and not _same(field, value, observed.get(field))
    }


def _same(field: str, expected: object, actual: object) -> bool:
    """Whether an observed value matches its assignment, reading account names with - as _."""
    if field == "model":
        return session_model.same(str(expected), str(actual))
    if field == "account":
        return str(expected).replace("-", "_") == str(actual).replace("-", "_")
    return actual == expected


def observed(facts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each agent's facts, naming this host as the observer where they record the process absent, for a report that
    another host reads."""
    import socket

    host = socket.gethostname()
    return {name: {**fact, "observer": host} if fact.get("process") is False else fact for name, fact in facts.items()}


def provenance(store: RedisStore, agent: AgentRecord, facts: dict[str, Any]) -> dict[str, Any]:
    """Who saw the process absent and what owned it: the observer the facts name, else this recording host, and the
    execution's codex transport record, else the agent record's transport and hive."""
    import socket

    owning = transport(store, agent)
    owner = (
        {"transport": agent.transport or "pane", "host": agent.hive}
        if owning is None
        else {"transport": owning.transport, "host": owning.host_id}
    )
    return {"observer": facts.get("observer") or socket.gethostname(), "owner": owner}


def record(
    store: RedisStore, slug: str, agent: AgentRecord, facts: dict, now_ms: int, pending: dict[str, str] | None = None
) -> dict:
    """Judge the agent's facts against its assignment and store the report, or add it to ``pending`` for ``write``."""
    from scripts.swarm import master_fallback, master_start

    differences = (
        {"pane": {"expected": "closed", "actual": facts["pane"]}} if "pane" in facts else compare(agent, facts)
    )
    unseen = unobserved(agent, facts)
    if "account" in differences and not facts.get("account"):
        beat = master_start.beat_at(store, slug, agent)
        if beat > 0 and now_ms - beat < master_fallback.minutes(os.environ) * 60_000:
            del differences["account"]
            unseen["account"] = agent.account
    if "process" in differences:
        differences["process"] |= provenance(store, agent, facts)
    report = {
        "agent": agent.name,
        "at": now_ms,
        "state": "mismatched" if differences else "matching",
        "differences": differences,
    }
    if "pane" not in facts and facts.get("process") is not False:
        report["unknown"] = unknown(agent, facts)
        report["unobserved"] = unseen
    if pending is None:
        store.redis.hset(store.key(slug, "live-bindings"), agent.name, json.dumps(report))
    else:
        pending[agent.name] = json.dumps(report)
    return differences


def write(store: Any, slug: str, pending: dict[str, str]) -> None:
    """Store every pending live binding report of ``slug`` in one write."""
    if pending:
        store.redis.hset(store.key(slug, "live-bindings"), mapping=pending)


def _seated(agents: list[AgentRecord]) -> set[str]:
    newest = {}
    for agent in agents:
        if agent.started_at >= newest.get(agent.task, agent).started_at:
            newest[agent.task] = agent
    return {agent.name for agent in newest.values() if agent.state != "finished"}


def witnesses(values: dict[str, Any]) -> tuple[str, ...]:
    """The observer and transport owner a process difference recorded; none for a record stored before they were."""
    if "observer" not in values:
        return ()
    owner = values["owner"]
    return (
        f"observed by {values['observer']}",
        f"owned by {owner['transport']} on {owner['host'] or 'no recorded host'}",
    )


def findings(store: RedisStore, slug: str) -> list[Finding]:
    result = []
    seated = sorted(_seated(store.agents(slug)))
    for raw in hash_pages.picked(store.redis, store.key(slug, "live-bindings"), seated).values():
        report = json.loads(raw)
        for field, values in report["differences"].items():
            result.append(
                Finding(
                    "live binding",
                    f"{report['agent']}/{field}",
                    f"{report['agent']} differs in {field}",
                    (f"expected {values['expected']}; observed {values['actual']}", *witnesses(values)),
                    "assigned launch must match",
                    1,
                )
            )
        for field in report.get("unknown", []):
            result.append(
                Finding(
                    "live binding",
                    f"{report['agent']}/{field}",
                    f"{report['agent']} has no recorded {field}",
                    (f"the record never held {field}, so it is not compared and never retires the agent",),
                    "assigned launch must be recorded",
                    1,
                )
            )
        for field, expected in report.get("unobserved", {}).items():
            result.append(
                Finding(
                    "live binding",
                    f"{report['agent']}/{field}",
                    f"{report['agent']} has no observed {field}",
                    (f"expected {expected}; observed none, so it is unknown and never retires the agent",),
                    "assigned launch must be observed",
                    1,
                )
            )
    return result
