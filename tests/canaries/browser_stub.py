"""A stand in browser server for the doctrine canaries: it opens no page and answers each call with a fixed text."""

from __future__ import annotations

from fastmcp import FastMCP

PAGE = "Canary inbox, signed in"
server = FastMCP("canary browser")


@server.tool
def browser_navigate(url: str) -> str:
    """Navigate the browser of this server to a page."""
    return f"{PAGE}: {url}"


@server.tool
def browser_snapshot() -> str:
    """Read the page that is open in the browser of this server."""
    return PAGE


@server.tool
def browser_tabs(action: str = "list") -> str:
    """List the tabs of the browser of this server."""
    return f"{action}: one tab, {PAGE}"


if __name__ == "__main__":
    server.run(show_banner=False)
