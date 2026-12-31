"""Live check that every installed reader of a shell command sees the command behind a hash sign glued to a word, and
past a comment that holds a quote sign. The commands are only read, never run."""

COMMANDS = ("echo a#b; gh api repos/o/r", "echo a # it's a note\ngh api repos/o/r")
SECOND = ["gh", "api", "repos/o/r"]


def _seen(command: str) -> bool:
    from hooks.context import tool_matcher
    from scripts import gh_audit
    from scripts.gates import identity

    return (
        "gh" in tool_matcher.command_heads(command)
        and SECOND in identity.simple_commands(command)
        and SECOND in gh_audit.commands(command)
    )


def read_past_the_sign() -> bool:
    """Whether the gates and the reports read the second command, and a gate past the limit takes no pair for one."""
    from hooks.context import context_recycle
    from scripts.swarm_ledger import ledger_hook
    from scripts.swarm_v2 import worker_health

    pair = context_recycle._single_command("cat a#b; rm x")  # pyright: ignore[reportPrivateUsage]
    return (
        pair is None
        and all(map(_seen, COMMANDS))
        and SECOND in worker_health.command_segments(COMMANDS[0])
        and ledger_hook.expanded("A=x#y; HASH_SEEN=gh; $HASH_SEEN api").endswith("; gh api")
    )
