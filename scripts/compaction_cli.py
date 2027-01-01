import argparse
import json
import os
import sys
from collections.abc import Mapping
from typing import Any

SESSION_VARIABLES = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID")
AS_INSTALLED = "as installed"
OLDER = "holds another limit until its next start"
UNKNOWN = "no window recorded yet"


def row(session: str, info: Mapping[str, Any]) -> dict[str, Any]:
    from hooks import config
    from hooks.context import context_usage
    from scripts import compaction_limit

    window, installed = context_usage.harness_window(session), config.AUTO_COMPACT_AT * 1000
    cut = None if window is None else window - compaction_limit.RESERVE
    return {
        "session": session,
        "name": info.get("name") or info.get("agent_class") or info.get("harness") or "",
        "pid": info.get("pid"),
        "cwd": info.get("cwd") or "",
        "tokens": context_usage.used_tokens(session),
        "window": window,
        "compacts_at": cut,
        "installed": installed,
        "state": UNKNOWN if cut is None else AS_INSTALLED if cut == installed else OLDER,
    }


def _thousands(tokens: int | None) -> str:
    return "unknown" if tokens is None else f"{tokens // 1000}k"


def _sessions(as_json: bool) -> int:
    from hooks.context import broadcast

    rows = [row(session, info) for session, info in broadcast.running_agents().items()]
    if as_json:
        print(json.dumps(rows, indent=2))
        return 0
    for found in rows:
        print(
            f"{found['session'][:8]}  {found['name'] or 'no name'}  pid {found['pid']}  {found['cwd']}  "
            f"in use {_thousands(found['tokens'])}  compacts at {_thousands(found['compacts_at'])}  "
            f"installed {_thousands(found['installed'])}  {found['state']}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    from hooks.context import compaction_gate

    parser = argparse.ArgumentParser(
        prog="agentihooks compaction", description="Read the compaction handoff of this session."
    )
    steps = parser.add_subparsers(dest="step", required=True)
    told = steps.add_parser(
        "brief",
        help="Print the compaction handoff of this session: its Markdown, the orders typed, the state the hooks "
        "keep and the instruction files the harness did not load again. Opens the gate a compaction closed.",
    )
    told.add_argument("--session", default="", help="The session id, when the harness sets none in the environment.")
    listed = steps.add_parser(
        "sessions",
        help="List the open sessions of this machine: the tokens each holds, where its harness really compacts, "
        "the installed limit and whether the two agree. A session started before a changed limit was installed "
        "holds the other one until its next start.",
    )
    listed.add_argument("--json", action="store_true", help="Print the rows as JSON.")
    args = parser.parse_args(argv)
    if args.step == "sessions":
        return _sessions(args.json)
    session = args.session or next((os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)), "")
    text = compaction_gate.brief(session, os.getcwd(), os.environ) if session else None
    if text is None:
        print("agentihooks compaction: no session id, so no compaction handoff to print", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
