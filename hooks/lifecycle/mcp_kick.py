import sys


def kick() -> None:
    from scripts import mcp_daemon

    if not mcp_daemon.ensure():
        print("[agentihooks] MCP daemon could not start; run agentihooks mcp start.", file=sys.stderr)
