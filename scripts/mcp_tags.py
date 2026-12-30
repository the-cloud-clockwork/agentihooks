"""agentihooks mcp tags: the tags the calling session holds, which choose what the shared MCP server shows it."""

import argparse
import asyncio

from hooks.mcp._tags import session_tags

NONE = "this session holds no tag: it is shown the components that ask for none"


def main(argv: list[str]) -> int:
    """Print one tag a line; the first argument is the action itself."""
    argparse.ArgumentParser(prog="agentihooks mcp tags", description=__doc__).parse_args(argv[1:])
    print("\n".join(sorted(asyncio.run(session_tags()))) or NONE)
    return 0
