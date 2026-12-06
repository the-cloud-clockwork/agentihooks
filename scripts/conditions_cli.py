"""Options of the agentihooks conditions command and its local only report."""

from __future__ import annotations

import argparse
from typing import Any


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Register the conditions command's options on *parser*."""
    parser.add_argument("action", nargs="?", default="list", choices=["list"], help="Conditions action")
    parser.add_argument("--step", choices=["pre", "post", "stop", "start"], help="Only this step")
    parser.add_argument("--tool", default="", help="Show which conditions fire for this tool name")
    parser.add_argument("--command", dest="bash_command", default="", help="Bash command to match with --tool Bash")
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="List active conditions a hive never loads (outside a committed and pushed git path); exit 1 if any",
    )


def scoped(listed: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    """The local only entries of the step *args* names; a tool or command filter is refused."""
    if getattr(args, "tool", "") or getattr(args, "bash_command", ""):
        raise SystemExit("agentihooks conditions: --local-only takes --step but not --tool or --command")
    step = getattr(args, "step", None)
    return [entry for entry in listed if step is None or entry["step"] == step]


def report(listed: list[dict[str, Any]]) -> int:
    """Print the conditions a hive never loads and return the exit code: 1 when there is any, else 0."""
    if not listed:
        print("No local only conditions: every active condition is in a committed and pushed git path.")
        return 0
    print(f"Local only conditions: {len(listed)} (hives load conditions only from the root bundle in git)")
    for entry in listed:
        print(f"  {entry['source']:<22} {entry['reason']:<22} {entry['path']}")
    return 1
