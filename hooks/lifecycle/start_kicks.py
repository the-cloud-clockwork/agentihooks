from hooks.lifecycle import codex_refresh_kick, codex_take_over_kick, login_warning_kick


def kick() -> None:
    """Start the background work every session start may owe."""
    from hooks.lifecycle import mcp_kick

    mcp_kick.kick()
    codex_refresh_kick.kick()
    codex_take_over_kick.kick()
    login_warning_kick.kick(start=True)
