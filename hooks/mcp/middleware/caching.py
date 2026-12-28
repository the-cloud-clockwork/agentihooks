from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext

LISTS = frozenset({"tools/list", "resources/list", "resources/templates/list", "prompts/list"})


class HttpListCache:
    def __init__(self, cache_ttl: int = 30) -> None:
        self.cache_ttl = cache_ttl

    async def __call__(self, context: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
        result = await call_next(context)
        if (
            context.request is not None
            and context.method in LISTS
            and context.protocol_version >= "2026-07-28"
            and isinstance(result, dict)
        ):
            return {**result, "ttlMs": self.cache_ttl * 1000, "cacheScope": "private"}
        return result
