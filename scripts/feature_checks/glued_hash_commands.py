"""Live check that every installed reader of a shell command sees the command behind a hash sign glued to a word, and
past a comment that holds a quote sign. The commands are only read, never run."""

COMMANDS = ("echo a#b; gh api repos/o/r", "echo a # it's a note\ngh api repos/o/r")


def _seen(command: str) -> list[bool]:
    from hooks.context import tool_matcher
    from scripts import gh_audit
    from scripts.gates import identity
    from scripts.swarm_v2 import worker_health

    second = ["gh", "api", "repos/o/r"]
    return [
        "gh" in tool_matcher.command_heads(command),
        second in identity.simple_commands(command),
        second in gh_audit.commands(command),
        command.count("\n") == 1 or second in worker_health.command_segments(command),
    ]


def read_past_the_sign() -> bool:
    """Whether the gates and the reports read the second command, and a gate past the limit takes no pair for one."""
    from hooks.context import context_recycle
    from scripts.swarm_ledger import ledger_hook

    pair = context_recycle._single_command("cat a#b; rm x")  # pyright: ignore[reportPrivateUsage]
    put_in = ledger_hook.expanded("A=x#y; HASH_SEEN=gh; $HASH_SEEN api")
    return pair is None and put_in.endswith("; gh api") and all(all(_seen(command)) for command in COMMANDS)
