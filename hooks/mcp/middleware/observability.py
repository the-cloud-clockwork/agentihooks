from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import TYPE_CHECKING, Any, cast

from hooks import common, config

if TYPE_CHECKING:
    from fastmcp.server.middleware import Middleware


DOCTRINE = "doctrine://"
ADDRESS = re.compile(r"doctrine://(?:[\w./#:§-]|%20|%23|%C2%A7){0,200}")
DOCTRINE_TOOL = "doctrine_read"
DOCUMENT = re.compile(r"[\w./# §-]{1,120}")


def log(message: str, payload: dict[str, Any] | None = None) -> None:
    common.log(message, payload, log_file=config.AGENTIHOOKS_HOME / "logs" / "mcp.log")


class ServerLog(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        log(record.getMessage())


def _target(message: Any) -> str:
    """The tool a request calls and the doctrine document it reads; every other argument and address stays out."""
    address = str(getattr(message, "uri", ""))
    if address.startswith(DOCTRINE):
        return address if ADDRESS.fullmatch(address) else DOCTRINE
    tool = str(getattr(message, "name", ""))
    given = cast("dict[str, object]", getattr(message, "arguments", None) or {})
    document = str(given.get("id") or "")
    if tool == DOCTRINE_TOOL and (DOCUMENT.fullmatch(document) or ADDRESS.fullmatch(document)):
        return f"{tool}:{document.replace(' ', '_')}"
    return tool


def middleware() -> list[Middleware]:
    if os.getenv("AGENTIHOOKS_MCP_LOG", "").strip() != "1":
        return []

    from fastmcp.server.middleware import CallNext, MiddlewareContext
    from fastmcp.server.middleware.logging import LoggingMiddleware
    from fastmcp.server.middleware.timing import TimingMiddleware

    class SafeLogging(LoggingMiddleware):
        def _create_before_message(self, context: MiddlewareContext[Any]) -> dict[str, str | int | float]:
            message = super()._create_before_message(context)
            target = _target(context.message)
            return {**message, "target": target} if target else message

        def _create_error_message(
            self, context: MiddlewareContext[Any], start_time: float, error: Exception
        ) -> dict[str, str | int | float]:
            message = super()._create_error_message(context, start_time, error)
            message["error"] = type(error).__name__
            return message

    class SafeTiming(TimingMiddleware):
        async def on_request(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
            started = time.perf_counter()
            outcome = "success"
            try:
                return await call_next(context)
            except Exception:
                outcome = "error"
                raise
            finally:
                self.logger.log(
                    self.log_level,
                    json.dumps(
                        {
                            "event": "request_timing",
                            "method": context.method or "unknown",
                            "outcome": outcome,
                            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                        }
                    ),
                )

    logger = logging.Logger("agentihooks.mcp", level=logging.INFO)
    logger.addHandler(ServerLog())
    return [SafeLogging(logger=logger), SafeTiming(logger=logger)]
