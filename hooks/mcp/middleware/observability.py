from __future__ import annotations

import json
import logging
import os
import time
from typing import TYPE_CHECKING, Any

from hooks import common, config

if TYPE_CHECKING:
    from fastmcp.server.middleware import Middleware


def log(message: str, payload: dict[str, Any] | None = None) -> None:
    common.log(message, payload, log_file=config.AGENTIHOOKS_HOME / "logs" / "mcp.log")


class ServerLog(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        log(record.getMessage())


def middleware() -> list[Middleware]:
    if os.getenv("AGENTIHOOKS_MCP_LOG", "").strip() != "1":
        return []

    from fastmcp.server.middleware import CallNext, MiddlewareContext
    from fastmcp.server.middleware.logging import LoggingMiddleware
    from fastmcp.server.middleware.timing import TimingMiddleware

    class SafeLogging(LoggingMiddleware):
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
