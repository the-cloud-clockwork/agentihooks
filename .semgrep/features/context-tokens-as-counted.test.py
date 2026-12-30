from hooks.context.context_usage import context_tokens, tokens_in_context


def tokens_from_the_percent(context_window: dict[str, float]) -> int:
    size = context_window["context_window_size"]
    # ruleid: feature-context-tokens-as-counted
    return int(size * context_window["used_percentage"] / 100)


def shown_from_the_percent(ctx_size: int, used_pct: float) -> int:
    # ruleid: feature-context-tokens-as-counted
    used = int(ctx_size * used_pct / 100) if ctx_size else 0
    return used


def percent_first(used_pct: float, ctx_size: int) -> int:
    # ruleid: feature-context-tokens-as-counted
    return round(used_pct * ctx_size / 100)


def whole_division(window_size: int, percent: int) -> int:
    # ruleid: feature-context-tokens-as-counted
    return window_size * percent // 100


def share_first(window_size: int, percent: float) -> float:
    # ruleid: feature-context-tokens-as-counted
    return window_size * (percent / 100)


def counted_stood_in_by_hand(context_window: dict[str, float], size: int, percentage: float) -> int:
    # ruleid: feature-context-tokens-as-counted
    return context_tokens(context_window) or int(size * percentage / 100)


def tokens_as_counted(context_window: dict[str, float]) -> int:
    # ok: feature-context-tokens-as-counted
    return tokens_in_context(context_window)


def bar_cells(width: int, pct: float) -> int:
    # ok: feature-context-tokens-as-counted
    return int(width * pct / 100)
