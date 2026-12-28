from hooks.context.context_usage import context_tokens


def tokens_from_the_percent(context_window: dict) -> int:
    size = context_window["context_window_size"]
    # ruleid: feature-context-tokens-as-counted
    return int(size * context_window["used_percentage"] / 100)


def shown_from_the_percent(ctx_size: int, used_pct: float) -> int:
    # ruleid: feature-context-tokens-as-counted
    used = int(ctx_size * used_pct / 100) if ctx_size else 0
    return used


def tokens_as_counted(context_window: dict) -> int:
    size = context_window["context_window_size"]
    # ok: feature-context-tokens-as-counted
    return context_tokens(context_window) or int(size * context_window["used_percentage"] / 100)


def shown_as_counted(context_window: dict, ctx_size: int, used_pct: float) -> int:
    # ok: feature-context-tokens-as-counted
    return context_tokens(context_window) or (int(ctx_size * used_pct / 100) if ctx_size else 0)


def bar_cells(width: int, pct: float) -> int:
    # ok: feature-context-tokens-as-counted
    return int(width * pct / 100)
