"""The agentihooks brain command: the brain connector of the present home, or the adapter where none serves it."""

from __future__ import annotations

import argparse
import os
import sys

from hooks.connectors import brain
from hooks.connectors.contract import ConnectorError
from hooks.connectors.host import Caller
from hooks.targets import current_target
from scripts.profiles import doctrine

OK = "\033[32m[OK]\033[0m"


def _status(caller: Caller) -> None:
    status = brain.status(caller)
    if brain.served(caller):
        reported = status.pop("status", {})
        for name, value in [("connector", brain.NAME), *status.items(), *reported.items()]:
            print(f"  {f'{name}:':<11} {value}")
        return
    print(f"  enabled:    {status.get('enabled')}")
    print(f"  source:     {status.get('source_type')} → {status.get('source_path')}")
    print(f"  channel:    {status.get('channel')}")
    print(f"  entries:    {status.get('entry_count')}")
    print(f"  hash:       {status.get('content_hash') or '(none)'}")
    print(f"  refresh:    every {status.get('refresh_tool_calls')} tool calls")


def run(args: argparse.Namespace) -> None:
    """Show or refresh the brain of the present home, naming a connector that fails or does not load."""
    home = doctrine.session_home(os.environ) or doctrine.installed_home()
    caller = Caller(home, "", os.getcwd(), current_target())
    if fault := brain.left_out(caller):
        print(f"Warning: {fault}; the brain adapter answers in its place", file=sys.stderr)
    if args.action == "status":
        _status(caller)
        return
    try:
        published = brain.refresh(caller)
    except ConnectorError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if published:
        print(f"{OK} Brain content refreshed and published.")
    else:
        print("No changes (content unchanged or source empty).")
