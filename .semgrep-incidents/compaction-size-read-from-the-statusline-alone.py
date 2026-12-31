from hooks import config
from hooks.context import context_usage
from hooks.context.context_usage import used_tokens
from hooks.targets import current_target


def size(session: str) -> tuple[int | None, int]:
    limit = config.AUTO_COMPACT_AT * 1000
    # ok: compaction-size-read-from-the-statusline-alone
    used = context_usage.used_tokens(session)
    if used is None and current_target() == "codex":
        from scripts.codex_context import codex_context

        found = codex_context(session)
        if found:
            return found.used, min(limit, found.window * 90 // 95)
    return used, limit


def the_edge_from_the_statusline_alone(session: str) -> bool:
    # ruleid: compaction-size-read-from-the-statusline-alone
    tokens = context_usage.used_tokens(session) or 0
    return tokens >= 550_000


def the_edge_from_either_harness(session: str) -> bool:
    # ok: compaction-size-read-from-the-statusline-alone
    used, limit = size(session)
    return (used or 0) >= limit - 50_000


def the_size_after_from_the_name_alone(session: str) -> int | None:
    # ruleid: compaction-size-read-from-the-statusline-alone
    return used_tokens(session)
