import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Any, Callable

from hooks.secrets import redact

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import RedisStore

MESSAGE_LIMIT = 200
COMMAND_TIMEOUT_S = 20
STATUS = re.compile(r"(?:server refused|credential): (\d{3})")
CREDENTIAL_ENV = (
    "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL",
    "AGENTIHOOKS_LEDGER_AGENT_TOKEN",
    "AGENTIHOOKS_CONTROLLER_CREDENTIAL",
)


def checked(probe: Callable[[], object]) -> bool:
    try:
        return bool(probe())
    except Exception:
        return False


def scrubbed(text: str) -> str:
    for name in CREDENTIAL_ENV:
        if value := os.environ.get(name):
            text = text.replace(value, f"[REDACTED:{name}]")
    return " ".join(redact(text, mode="strict").split())[:MESSAGE_LIMIT]


def error_class(exc: Exception) -> str:
    cause = exc.__cause__
    if isinstance(cause, SystemExit) and type(cause) is not SystemExit:
        return type(cause).__name__
    return type(exc).__name__


def failure(probe: Callable[[], object]) -> dict[str, Any] | None:
    try:
        if probe():
            return None
    except Exception as exc:
        status = STATUS.search(str(exc))
        return {
            "error": error_class(exc),
            "status": int(status[1]) if status else None,
            "message": scrubbed(str(exc)),
        }
    return {"error": "falsy result", "status": None, "message": ""}


def timed_failure(probe: Callable[[], object]) -> dict[str, Any] | None:
    began = time.monotonic()
    error = failure(probe)
    return error and {**error, "duration_ms": round((time.monotonic() - began) * 1000)}


def github_ready() -> bool:
    mode = os.environ.get("HIVE_GITHUB_AUTH_MODE")
    app = mode == "app" if mode else bool(os.environ.get("AGENTIHOOKS_HIVE_ID"))
    return checked(
        lambda: (
            subprocess.run(
                ["gh", "api", "installation/repositories" if app else "user", "--silent"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            ).returncode
            == 0
        )
    )


def _output(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def kubectl_ready() -> bool:
    """kubectl reaches the cluster through the hive's read only config and lists its nodes."""
    return bool(_output(["kubectl", "get", "nodes", "--request-timeout=10s", "-o", "name"]))


def git_identity_ready() -> bool:
    """The hive user has a global git name and email, so agent commits carry an author."""
    return all(_output(["git", "config", "--global", f"user.{field}"]) for field in ("name", "email"))


def headed(redis: "StoreClient", hive: str) -> bool:
    """The hive hosts an operator interface, so it takes workstation tasks and runs the workstation's tools."""
    from scripts.hive import registry

    return (registry.show(redis, hive) or {}).get("ui") == "yes"


def headed_checks(report: dict[str, Any]) -> dict[str, bool]:
    """The kubectl and git identity checks a headed hive runs, none on a headless one."""
    context: dict[str, Any] = report["context"]
    if not context.get("headed"):
        return {}
    return {"kubectl": checked(kubectl_ready), "git_identity": checked(git_identity_ready)}


def transcript_ready(folder: str) -> bool:
    """Claude makes the folder with its first transcript, so a missing one is judged by its nearest existing parent."""
    if not folder:
        return False
    path = Path(folder)
    with TemporaryFile(dir=next(place for place in (path, *path.parents) if os.path.lexists(place))):
        return True


def settings_ready(context: dict) -> bool:
    from scripts.swarm.live_binding import hooks

    return hooks(Path(context["home"]), context["harness"])


def pane_ready(pane: str) -> bool:
    from scripts.swarm.runtime import herdr_call

    return bool(pane) and pane in {row["pane_id"] for row in herdr_call(["pane", "list"])["panes"]}


def _status(store: "RedisStore", slug: str) -> bool:
    """Read one small key of the swarm, which any login that may read its status may read; a missing one passes."""
    from scripts.swarm import tick_activity

    tick_activity.read(store, slug)
    return True


def _verdict(redis, store, slug, execution):
    key, field = store.key(slug, "findings"), f"join-check-{execution}"
    try:
        redis.hset(key, field, "join")
        return redis.hget(key, field) in ("join", b"join")
    finally:
        redis.hdel(key, field)


def redis_checks(redis: "StoreClient", slug: str, execution: str) -> dict[str, Any]:
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    task = f"join-check-{execution}"
    found = {
        "redis_claim": timed_failure(lambda: store.claim(slug, task, execution, 60_000)),
        "redis_release": timed_failure(lambda: store.release(slug, task, execution)),
    }
    checked(lambda: redis.delete(store.key(slug, "claim", task, "generation")))
    found["redis_status"] = timed_failure(lambda: _status(store, slug))
    found["redis_verdict"] = timed_failure(lambda: _verdict(redis, store, slug, execution))
    errors = {name: error for name, error in found.items() if error}
    passed = {name: name not in errors for name in found}
    return {**passed, "errors": errors} if errors else passed


def cheap(redis: "StoreClient", report: dict[str, Any]) -> dict[str, Any]:
    from scripts.master_claude_login import rendered_chain, rendered_overlays

    context = report["context"]
    return {
        **redis_checks(redis, report["slug"], report["execution_id"]),
        "transcript": checked(lambda: transcript_ready(context["transcript_dir"])),
        "profile": checked(lambda: context["profile"] in rendered_chain(Path(context["home"]), report.get("agent"))),
        "settings": checked(lambda: settings_ready(context)),
        "pane": checked(lambda: pane_ready(context["pane"])),
        "started_at": report["started_at"] > 0,
        "brain": checked(lambda: "brain" in rendered_overlays(Path(context["home"]), report.get("agent"))),
    }


def ledger_checks(report: dict[str, Any]) -> dict[str, Any]:
    from scripts.swarm.ledger_client import LedgerClient, _op

    ledger = LedgerClient()
    checks = report.get("checks", {})
    slug, name = report["slug"], report["agent"]
    probes = {
        "ledger_join": lambda: ledger.join(slug, name, "member") is None,
        "ledger_write": lambda: ledger._call(slug, [_op("ack", name, rev=0)]),
    }
    errors = {
        check: error for check, probe in probes.items() if checks.get(check) is not True and (error := failure(probe))
    }
    passed = {check: check not in errors for check in probes}
    return {**passed, "errors": errors} if errors else passed


def startup(redis: "StoreClient", report: dict[str, Any]) -> dict[str, Any]:
    local, ledger = cheap(redis, report), ledger_checks(report)
    checks = {**local, **ledger, "github": github_ready(), **headed_checks(report)}
    errors = {**local.get("errors", {}), **ledger.get("errors", {})}
    return {**checks, "errors": errors} if errors else checks
