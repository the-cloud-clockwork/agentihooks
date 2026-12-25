"""Plans MCP category: plan_ingest puts a plan file or inline text into a ledger, as agentihooks plan ingest does."""

import json
import subprocess
import sys
import tempfile
from argparse import Namespace
from collections.abc import Mapping
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from hooks.mcp._session import caller_environ, caller_path, env_fallback_allowed
from hooks.mcp._tools import tool

NETWORK = "plan_ingest cannot name the author: the request carries no agent name"


def _as_caller(args: Namespace, environ: Mapping[str, str]) -> dict[str, Any]:
    """The ingest in a process of its own: the ledger and inbox clients under it take their identity from os.environ."""
    from scripts.plans.ingest import IngestError

    command = [sys.executable, "-P", "-m", "scripts.install", "plan", "ingest", args.path, "--ledger", args.ledger]
    done = subprocess.run(
        [*command, *(["--dry-run"] if args.dry_run else [])],
        env=dict(environ),
        cwd=environ.get("PWD") or None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise IngestError(done.stderr.strip() or f"plan ingest exited {done.returncode}")
    return json.loads(done.stdout.splitlines()[-1])


def run(path: str, text: str, ledger: str, dry_run: bool) -> dict[str, Any]:
    """One ingest as the tool's JSON: success, plan, phases and the swarm state, or success false with the refusal."""
    environ = caller_environ()
    if not env_fallback_allowed() and not environ.get("AGENTIHOOKS_AGENT_NAME"):
        return {"success": False, "error": NETWORK}
    if bool(path) == bool(text):
        return {"success": False, "error": "pass exactly one of path or text"}
    if path == "-":
        return {"success": False, "error": "standard input is the MCP channel; pass the plan as text"}
    try:
        source = caller_path(path) if path else ""
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    from scripts.plans import ingest

    with tempfile.TemporaryDirectory() as folder:
        if text:
            source = str(Path(folder) / "inline.md")
            Path(source).write_bytes(text.encode())
        args = Namespace(path=source, ledger=ledger, dry_run=dry_run, repo="")
        try:
            if env_fallback_allowed():
                with redirect_stdout(sys.stderr):
                    result = ingest.ingest(args, environ)
            else:
                result = _as_caller(args, environ)
        except (ingest.IngestError, SystemExit, OSError) as exc:
            return {"success": False, "error": str(exc)}
    state = result.pop("swarm", "dry run")
    return {"success": True, **result, "state": state}


def plan_ingest(ledger: str, path: str = "", text: str = "", dry_run: bool = False) -> str:
    """Put a plan into a ledger as linked phases and slices in one atomic batch; a rerun reports already ingested.

    Args:
        ledger: the target ledger slug.
        path: a plan file: init-swarm JSON, markdown with phase markers, or any markdown.
        text: the plan as inline text, instead of path.
        dry_run: report what would be written and write nothing.
    """
    return json.dumps(run(path, text, ledger, dry_run))


def register(mcp: Any) -> None:
    """Register the plan_ingest tool."""
    tool(mcp)(plan_ingest)
