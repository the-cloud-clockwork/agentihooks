import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.claude_quota_balancer import RouteDecision


def fallback_line(reason: object) -> str:
    return f"[agenti] router unavailable ({reason}); launching bare Claude"


def launch_claude(binary: str, args: list[str], environ: Mapping[str, str]) -> None:
    from scripts.claude_quota_balancer import model_launch_args
    from scripts.hive.account_slots import execute
    from scripts.quick.recipe import execute_native
    from scripts.routing.envs import claude_command

    child = dict(environ)
    child.pop("AGENTIHOOKS_ROUTE_ACCOUNT", None)
    command = claude_command(binary, model_launch_args(args, "unrouted", child))
    execute("claude", "unrouted", child, lambda env: execute_native("claude", command, env, execvpe=os.execvpe))


def launch_routed(binary: str, args: list[str], decision: "RouteDecision", environ: Mapping[str, str]) -> None:
    from scripts.claude_quota_balancer import launch_environment, model_launch_args
    from scripts.hive.account_slots import execute
    from scripts.quick.recipe import execute_native
    from scripts.routing.envs import claude_command

    def invoke(env: dict[str, str]) -> None:
        command = claude_command(binary, model_launch_args(args, decision.account, env))
        execute_native("claude", command, env, execvpe=os.execvpe)

    execute("claude", decision.account, launch_environment(decision, environ), invoke)
