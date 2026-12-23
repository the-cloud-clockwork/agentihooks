import os
from collections.abc import Mapping


def launch_claude(binary: str, args: list[str], environ: Mapping[str, str]) -> None:
    from scripts.claude_quota_balancer import model_launch_args
    from scripts.hive.account_slots import execute
    from scripts.install import _claude_command
    from scripts.quick.recipe import execute_native

    child = dict(environ)
    child.pop("AGENTIHOOKS_ROUTE_ACCOUNT", None)
    command = _claude_command(binary, model_launch_args(args, "unrouted", child))
    execute("claude", "unrouted", child, lambda env: execute_native("claude", command, env, execvpe=os.execvpe))
