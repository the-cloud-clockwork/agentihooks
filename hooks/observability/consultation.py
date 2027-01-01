import hashlib
import json
import logging
import math
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec
from uuid import uuid4

from hooks.connectors import brain
from hooks.context import project_cache
from hooks.memory.api.ingest import Grant
from scripts.swarm_v2.keyspace import Namespace, key, stamp, sweep_legacy

SCHEMA = "CREATE TABLE IF NOT EXISTS consultation_event (scope TEXT, id TEXT, data TEXT, PRIMARY KEY(scope, id))"
COMMON = {"kind", "session", "task", "context"}
FIELDS = {
    "delivery": COMMON | {"purpose", "target", "pack_bytes", "delivery", "retrieval", "receipt_age_seconds"},
    "reference": COMMON | {"lesson", "incident"},
}
CHOICES = {
    "purpose": {"task_transition", "search", "refresh"},
    "target": {"claude", "codex", "copilot"},
    "delivery": {"delivered", "disabled", "unsupported_event", "missing", "deduplicated"},
    "retrieval": {"delivered", "empty", "failed", "missing"},
}
OPAQUE = {"session", "task", "context", "lesson", "incident"}
SEARCH_TOOLS = {"kb_search", "kb_brief", "brain_search_arcs"}
NO_MEMORY = "No project memory yet."
UNREACHABLE = "Stale project memory: the brain is unreachable"
RECEIPT_TTL = 14400
LOG = logging.getLogger(__name__)
P = ParamSpec("P")


class Metrics:
    def __init__(self, path: Path, namespace: Namespace, operators: frozenset[str] = frozenset()) -> None:
        self.path, self.namespace, self.operators = path, namespace, operators
        self.scope = key(namespace, "consultation-metrics")

    def _authorize(self, grant: Grant) -> None:
        if grant.corpus != self.namespace.brain or self.namespace.project not in grant.projects:
            raise PermissionError("consultation metrics scope refused")
        if self.namespace.project in {"", "unknown"}:
            raise PermissionError("consultation metrics require an attributed project")

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.execute(SCHEMA)
        return db

    def _opaque(self, kind: str, value: str) -> str:
        return key(self.namespace, kind, value)

    def _event(self, grant: Grant, event: dict) -> dict:
        kind = event.get("kind")
        if kind not in FIELDS or set(event) != FIELDS[kind]:
            raise ValueError("invalid consultation metric fields")
        if event["session"] != grant.principal:
            raise PermissionError("consultation metric actor refused")
        for name, choices in CHOICES.items():
            if name in event and event[name] not in choices:
                raise ValueError("invalid consultation metric category")
        if "pack_bytes" in event and (type(event["pack_bytes"]) is not int or event["pack_bytes"] < 0):
            raise ValueError("invalid consultation pack size")
        age = event.get("receipt_age_seconds")
        if age is not None and (type(age) not in {int, float} or not math.isfinite(age) or age < 0):
            raise ValueError("invalid consultation receipt age")
        identifiers = OPAQUE & event.keys()
        if any(not isinstance(event[name], str) or not event[name] for name in identifiers):
            raise ValueError("invalid consultation identifier")
        return {name: self._opaque(name, value) if name in identifiers else value for name, value in event.items()}

    def _insert(self, identifier: str, event: dict) -> str:
        data = json.dumps(event, sort_keys=True)
        db = self._connect()
        try:
            with db:
                db.execute("INSERT OR IGNORE INTO consultation_event VALUES (?, ?, ?)", (self.scope, identifier, data))
                stored = db.execute(
                    "SELECT data FROM consultation_event WHERE scope = ? AND id = ?", (self.scope, identifier)
                ).fetchone()[0]
                if stored != data:
                    raise ValueError("consultation operation replay differs")
        finally:
            db.close()
        return identifier

    def events(self, grant: Grant) -> list[dict]:
        self._authorize(grant)
        db = self._connect()
        try:
            return [
                {"id": identifier, **json.loads(data)}
                for identifier, data in db.execute(
                    "SELECT id, data FROM consultation_event WHERE scope = ? ORDER BY rowid", (self.scope,)
                )
            ]
        finally:
            db.close()

    def record(self, grant: Grant, operation: str, event: dict) -> str:
        self._authorize(grant)
        normalized = self._event(grant, event)
        if normalized["kind"] == "reference" and not any(
            _delivered(row) and all(row[name] == normalized[name] for name in ("session", "task", "context"))
            for row in self.events(grant)
        ):
            raise ValueError("reference requires delivered context")
        return self._insert(self._opaque("operation", json.dumps([grant.principal, operation])), normalized)

    def review(self, grant: Grant, identifier: str, assessment: dict) -> str:
        self._authorize(grant)
        if grant.principal not in self.operators:
            raise PermissionError("consultation review requires an operator grant")
        if not assessment or set(assessment) - {"usefulness"}:
            raise ValueError("invalid consultation review fields")
        target = next((row for row in self.events(grant) if row["id"] == identifier), None)
        if not target or target["kind"] == "review":
            raise ValueError("consultation review target unavailable")
        _assessment(target, assessment)
        return self._insert(
            self._opaque("review", identifier),
            {"kind": "review", "event": identifier, "actor": self._opaque("actor", grant.principal), **assessment},
        )

    def report(self, grant: Grant) -> dict:
        rows = self.events(grant)
        deliveries = [row for row in rows if row["kind"] == "delivery"]
        reviews = [row for row in rows if row["kind"] == "review"]
        references = [row for row in rows if row["kind"] == "reference"]
        latest = {row["session"]: row for row in deliveries if row["delivery"] != "deduplicated"}
        correlations = Counter((row["incident"], row["lesson"]) for row in references)
        return {
            "context_delivered": len(
                {(row["session"], row["task"], row["context"]) for row in deliveries if _delivered(row)}
            ),
            "context_referenced": len({(row["session"], row["task"], row["context"]) for row in references}),
            "operator_reviewed_useful": sum(row.get("usefulness") == "useful" for row in reviews),
            "operator_reviewed_irrelevant": sum(row.get("usefulness") == "irrelevant" for row in reviews),
            "context_delivery_failures": sum(
                row["delivery"] in {"disabled", "unsupported_event", "missing"} for row in deliveries
            ),
            "context_service_failures": sum(row["retrieval"] == "failed" for row in deliveries),
            "delivery_outcomes": dict(Counter(row["delivery"] for row in deliveries)),
            "degraded": any(not _delivered(row) for row in latest.values()),
            "correlations": [
                {"incident": incident, "lesson": lesson, "references": count}
                for (incident, lesson), count in sorted(correlations.items())
            ],
        }


def _delivered(row: dict) -> bool:
    return row.get("delivery") == "delivered" and row.get("retrieval") in {"delivered", "empty"}


def _assessment(target: dict, assessment: dict) -> None:
    if not _delivered(target) or assessment["usefulness"] not in {"useful", "irrelevant", "unknown"}:
        raise ValueError("usefulness requires delivered context and a valid assessment")


def runtime_namespace() -> Namespace:
    from hooks.context.project_identity import resolve_project

    identity = resolve_project(os.getcwd())
    return replace(project_cache.namespace(), project=identity.project_id if identity else "unknown")


def _best_effort(function: Callable[P, None]) -> Callable[P, None]:
    @wraps(function)
    def observe(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            function(*args, **kwargs)
        except (
            ArithmeticError,
            AttributeError,
            ImportError,
            LookupError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
            sqlite3.Error,
        ):
            LOG.warning("consultation metrics unavailable")

    return observe


def emit(session: str, operation: str, event: dict) -> None:
    from hooks.config import AGENTIHOOKS_HOME

    namespace = runtime_namespace()
    if namespace.project in {"", "unknown"}:
        return
    grant = Grant(session, namespace.brain, frozenset({namespace.project}))
    Metrics(Path(AGENTIHOOKS_HOME) / "brain/consultation.sqlite3", namespace).record(grant, operation, event)


def _consultation_path(session: str) -> Path:
    return project_cache._state_dir() / f"{key(project_cache.namespace(), 'consultation', session)}.json"


def consulted(session: str) -> dict[str, Any]:
    """The receipt of the brain text this session's task was last told, empty without one."""
    return project_cache._scoped(_consultation_path(session), project_cache.namespace(), "consultation")


def binding(swarm: str | None, task: str | None) -> dict[str, Any]:
    if not (swarm and task):
        return {}
    from scripts.gates.brain import bind, task_row
    from scripts.swarm_ledger.repository.folder import ledger_folder

    row = task_row(ledger_folder(os.environ), swarm, task)
    return bind(task, row, project_cache.namespace().brain) if row else {}


def classify(pack: str) -> str:
    from scripts.gates.brain import DELIVERED, EMPTY, FAILED

    lines = pack.splitlines()
    if any(line.startswith(UNREACHABLE) for line in lines):
        return FAILED
    return EMPTY if NO_MEMORY in lines else DELIVERED


def _consult(session: str, bound: dict[str, Any], pack: str) -> None:
    now = time.time()
    told = {
        "result": classify(pack),
        "digest": hashlib.sha256(pack.encode()).hexdigest(),
        "at": now,
        "expires": now + float(os.environ.get("AGENTIHOOKS_BRAIN_RECEIPT_TTL") or RECEIPT_TTL),
    }
    project_cache._write(
        _consultation_path(session), stamp(project_cache.namespace(), "consultation", {**bound, **told})
    )
    sweep_legacy(project_cache._state_dir())


def _delivery(session: str, pack: str | None, outcome: str, purpose: str) -> None:
    task = os.environ.get("AGENTIHOOKS_SWARM_TASK")
    swarm = os.environ.get("AGENTIHOOKS_SWARM")
    if not (swarm and task):
        return
    receipt = consulted(session)
    if outcome == "missing":
        from scripts.gates.brain import check

        bound = binding(swarm, task)
        if not bound or (receipt and not check(receipt, bound, time.time())):
            return
    unsaid = receipt["result"] if outcome == "deduplicated" else "missing"
    _delivered_event(
        session,
        task,
        receipt,
        purpose,
        pack_bytes=len((pack or "").encode()),
        outcome=outcome,
        retrieval=classify(pack) if pack else unsaid,
    )


def _connector(session: str, pack: str | None, purpose: str) -> None:
    """Record what the brain connector told the session: None when it failed, empty when it had nothing new."""
    from hooks.connectors.host import connector_settings

    if pack:
        bound = binding(os.environ.get("AGENTIHOOKS_SWARM"), os.environ.get("AGENTIHOOKS_SWARM_TASK"))
        if bound:
            _consult(session, bound, pack)
        _delivery(session, pack, "delivered", purpose)
    elif pack is not None and purpose == "refresh" and consulted(session):
        _delivery(session, pack, "deduplicated", purpose)
    elif connector_settings()["BRAIN_ENABLED"]:
        _delivery(session, None, "missing", purpose)


def _delivered_event(
    session: str, task: str, receipt: dict, purpose: str, *, pack_bytes: int, outcome: str, retrieval: str
) -> None:
    from hooks.targets import current_target

    context = json.dumps(
        [task, receipt.get("generation"), receipt.get("revision"), receipt.get("digest"), receipt.get("at")]
    )
    emit(
        session,
        f"delivery:{uuid4()}",
        {
            "kind": "delivery",
            "session": session,
            "task": task,
            "context": context,
            "purpose": purpose,
            "target": current_target(),
            "pack_bytes": pack_bytes,
            "delivery": outcome,
            "retrieval": retrieval,
            "receipt_age_seconds": max(0, time.time() - receipt["at"]) if receipt else None,
        },
    )


def _search(payload: dict) -> None:
    server, _, name = brain.direct_name(str(payload.get("tool_name"))).rpartition("__")
    if not server.startswith("mcp__") or name not in SEARCH_TOOLS:
        return
    task = os.environ.get("AGENTIHOOKS_SWARM_TASK")
    if not (os.environ.get("AGENTIHOOKS_SWARM") and task):
        return
    session = payload["session_id"]
    response = payload.get("tool_response", payload.get("tool_output"))
    text = response if isinstance(response, str) else json.dumps(response)
    _delivered_event(
        session,
        task,
        consulted(session),
        "search",
        pack_bytes=len(text.encode()),
        outcome="delivered",
        retrieval="delivered" if response else "empty",
    )


connector = _best_effort(_connector)
search = _best_effort(_search)
