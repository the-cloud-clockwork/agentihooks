from __future__ import annotations

from typing import Any

from fastmcp import FastMCP


def build_server() -> FastMCP[Any]:
    server: FastMCP[Any] = FastMCP("example")

    @server.tool(annotations={"readOnlyHint": True})
    def greet(name: str) -> str:
        return f"Hello, {name}"

    return server


if __name__ == "__main__":
    build_server().run()
