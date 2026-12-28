"""agentihooks mcp tags: the tags the calling session holds, which choose what the shared MCP server shows it."""

import asyncio

from hooks.mcp._tags import session_tags

NONE = "this session holds no tag: it is shown the components that ask for none"


def main() -> int:
    """Print one tag a line; exit 0."""
    print("\n".join(sorted(asyncio.run(session_tags()))) or NONE)
    return 0
