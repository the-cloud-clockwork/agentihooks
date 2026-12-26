"""What bounds one caller of the shared MCP server: the size of an answer, the rate of requests and what a log may hold."""

from __future__ import annotations

import time
from typing import Any

import mcp.types as mt
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.server.middleware.rate_limiting import RateLimitingMiddleware
from fastmcp.server.middleware.response_limiting import ResponseLimitingMiddleware

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.mcp._session import caller_value
from scripts.profiles import doctrine

RESPONSE_LIMIT = 80_000
PAGE = 1000
REQUESTS_PER_SECOND = 20.0
BURST = 200
CUT = f"\n\n[cut at {RESPONSE_LIMIT:,} characters: ask for a smaller part]"


def _caller(_context: MiddlewareContext[Any]) -> str:
    named = [caller_value(name) for name in ("AGENTIHOOKS_AGENT_NAME", *doctrine.HOMES)]
    return " ".join(filter(None, named)) or "unnamed"


class HttpRateLimit(RateLimitingMiddleware):
    """A steady rate with a burst for each caller of the network server; a call inside a process has no limit."""

    def __init__(self, per_second: float = REQUESTS_PER_SECOND, burst: int = BURST) -> None:
        super().__init__(max_requests_per_second=per_second, burst_capacity=burst, get_client_id=_caller)

    async def on_request(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        try:
            get_http_request()
        except RuntimeError:
            return await call_next(context)
        return await super().on_request(context, call_next)


def _component(message: object) -> str:
    if isinstance(message, mt.ReadResourceRequestParams):
        return str(message.uri).partition("?")[0]
    if isinstance(message, mt.CallToolRequestParams | mt.GetPromptRequestParams):
        return message.name
    return ""


class FailureLog(Middleware):
    """One log line per failed request: what was asked and the kind of failure, never an argument or a message."""

    async def on_message(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
        start = time.monotonic()
        try:
            return await super().on_message(context, call_next)
        except Exception as exc:
            log(
                "MCP request failed",
                {
                    "method": context.method or "",
                    "component": _component(context.message),
                    "error": type(exc).__name__,
                    "ms": round((time.monotonic() - start) * 1000),
                },
            )
            raise


def limits() -> list[Middleware]:
    """The middleware of the shared server, outermost first."""
    return [
        HttpRateLimit(),
        FailureLog(),
        ResponseLimitingMiddleware(max_size=RESPONSE_LIMIT, truncation_suffix=CUT),
    ]
