import argparse
import importlib
from collections.abc import Callable

DELEGATED_CLIS = {
    "agents": "scripts.agents.cli",
    "review": "scripts.review.cli",
    "msg": "scripts.inbox.cli",
    "recall": "scripts.recall.cli",
    "knowledge": "scripts.ledger_knowledge.cli",
    "instructions": "scripts.instruction_register.cli",
    "trace": "scripts.trace_cli",
    "deps": "scripts.deps_preflight",
    "gws": "scripts.gws_credentials",
    "quota": "scripts.agents_quota",
    "pane": "scripts.pane_restore",
    "plan": "scripts.plans.cli",
    "doctrine": "scripts.doctrine.cli",
    "mcp tags": "scripts.mcp_tags",
    "mcp config": "scripts.mcp_config",
    "mcp artifact-move": "scripts.lifecycle.artifact_move",
    "workflow": "scripts.workflows.cli",
    "headless": "scripts.headless.cli",
    "hive": "scripts.hive.cli",
    "hub": "scripts.hub.runner",
    "github-webhook": "scripts.hub.github_webhooks",
    "github-app": "scripts.github_app_cli",
    "swarm-terminal": "scripts.swarm_v2.herdr.operator_setup",
    "swarm-jump": "scripts.swarm_v2.kubernetes.jump",
    "accounts": "scripts.account_env",
    "access": "scripts.access_env",
    "secret-env": "scripts.secret_env",
    "timer": "scripts.scheduler.cli:timer",
    "stopwatch": "scripts.scheduler.cli:stopwatch",
    "cron": "scripts.scheduler.cli:cron",
    "judge": "scripts.judge.cli",
    "scout": "scripts.scout.cli",
    "forge": "scripts.forge.cli",
    "safety-nudge": "scripts.swarm.safety_nudge",
    "quick": "scripts.quick.cli",
    "seat": "scripts.seat_brief",
    "compaction": "scripts.compaction_cli",
    "progress-data": "scripts.swarm.progress_data",
    "progress-email": "scripts.swarm.progress_email",
    "duty-state": "scripts.swarm.duty_state",
    "ci-lab-scheduler": "scripts.ci_lab.contract:scheduler",
    "ci-lab-worker": "scripts.ci_lab.contract:worker",
    "ci": "scripts.ci_lab.evidence:ci",
    "state-bus": "scripts.events.state_bus_cli",
    "state-copy": "scripts.events.state_copy",
    "unread-keys": "scripts.swarm.unread_keys",
    "swarm-key": "scripts.swarm_key",
    "pod-code": "scripts.pod_code",
    "pod-read": "scripts.pod_read",
    "bus-backup": "scripts.bus_backup",
}


def add_read_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    add_parser("plan", help="Read only your task's plan chunk: read [--task ID] [--phase ID]")
    add_parser(
        "doctrine",
        help="Read a rendered profile's doctrine: index | read ID [--depth N] | lookup WORDS | check [--home HOME | "
        "--bundle [PATH] | --profile NAME] [--json] | canary --profile NAME --out DIR | "
        "reload [--profile NAME] [--dry-run | --clear]",
    )
    add_parser("swarm-key", help="Print one key of the swarm by its known name: KEY [FIELD] [--count | --life]")
    add_parser("pane", help="Show or run again the last command of a herdr pane: last | restore [--route SLUG]")
    add_parser(
        "pod-read", help="Read installed versions or thread counters: versions | threads [--pid PID] [--pod NAME]"
    )


def delegated_cli(argv: list[str]) -> Callable[[list[str]], int] | None:
    for name in (" ".join(argv[:2]), *argv[:1]):
        if name in DELEGATED_CLIS:
            module, _, function = DELEGATED_CLIS[name].partition(":")
            return getattr(importlib.import_module(module), function or "main")
