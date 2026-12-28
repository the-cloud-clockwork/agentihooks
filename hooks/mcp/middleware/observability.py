import json
import logging
import os
import time
from typing import Any

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.server.middleware.logging import LoggingMiddleware
from fastmcp.server.middleware.timing import TimingMiddleware

from hooks import common, config


def log(message: str, payload: dict[str, Any] | None = None) -> None:
    common.log(message, payload, log_file=config.AGENTIHOOKS_HOME / "logs" / "mcp.log")


class ServerLog(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        log("MCP request", json.loads(record.getMessage()))


class SafeLogging(LoggingMiddleware):
    def _format_message(self, message: dict[str, str | int | float]) -> str:
        return json.dumps(message)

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


def middleware() -> list[Middleware]:
    if os.getenv("AGENTIHOOKS_MCP_LOG", "").strip() != "1":
        return []
    logger = logging.Logger("agentihooks.mcp", level=logging.INFO)
    logger.addHandler(ServerLog())
    requests = SafeLogging(logger=logger)
    return [requests, SafeTiming(logger=logger)]
