"""Live check that no hook of the installed build speaks the text of the modules removed for only injecting: a start, a
helper start, a seated prompt, an accepted plan, a failed install, an Opus helper and twenty tool calls in all on Claude
and Codex, in a new process with the brain on, a repository to work in and a home that holds only a crowded MCP file, a
raised signal of the brain and an entry of its feed."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
TARGETS = ("claude", "codex")
KEPT = "session_id is `removed-hook-text-"
RULE = "a rule body of the project"
SIGNAL = "an emergency the brain raised"
FEED = "an arc the brain feed holds"
REMOVED = (
    "TOOL MEMORY",
    "DEPENDENCY INSTALL",
    "SEAT NOTES:",
    "Default effort:",
    "Consider using sonnet for this agent type",
    "TOKEN CONTROL ACTIVE",
    "MCP overhead",
    "Delivery requirements:",
    "LEDGER DECISION",
    "CI MANIFESTO",
    "[Project memory:",
    SIGNAL,
    FEED,
)
BANNERS = {"claude": 0, "codex": 2}
SESSION = """
import json
import os
import sys
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from hooks import hook_manager
from hooks.targets import emitter

base = {"session_id": f"removed-hook-text-{uuid.uuid4().hex}", "cwd": sys.argv[1]}
calls = [
    ("ExitPlanMode", {"plan": "# Ship it", "planFilePath": "/plans/ship.md"}, {"plan": "# Ship it"}),
    ("Bash", {"command": "pip install requests"}, {"stdout": "", "stderr": "No matching distribution", "exitCode": 1}),
    ("Agent", {"subagent_type": "Explore", "model": "opus", "prompt": "look"}, {"content": "done"}),
]
echo = ("Bash", {"command": "echo step"}, {"stdout": "step", "stderr": "", "exitCode": 0})
servers = {f"server{number}": {"command": "true"} for number in range(50)}
(Path.home() / ".claude.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
seat = {"AGENTIHOOKS_SWARM": "demo-swarm", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-4958"}
stored = ("_confirm_inbox", "_inject_refocus", "_swarm_heartbeat", "_swarm_ledger")


def tell(event, **fields):
    hook_manager.EVENT_HANDLERS[event]({**base, "hook_event_name": event, **fields})


with (
    patch("scripts.swarm.store.shared_client", return_value=None),
    patch("hooks.lifecycle.deps_kick.kick"),
    patch("hooks.lifecycle.guard.kick"),
    patch("hooks.lifecycle.start_kicks.kick"),
):
    tell("SessionStart", source="startup")
    tell("SubagentStart", agent_id="helper")
    with patch.dict(os.environ, seat), patch.multiple(hook_manager, **{step: Mock() for step in stored}):
        tell("UserPromptSubmit", prompt="Implement the plan.")
    for number in range(20):
        name, given, result = calls[number] if number < len(calls) else echo
        call = {"tool_name": name, "tool_input": given, "tool_use_id": f"call-{number}"}
        tell("PreToolUse", **call)
        tell("PostToolUse", **call, tool_response=result)
for _, text in emitter.drain_blocks():
    print(text)
"""


def told(home: Path, target: str) -> str:
    """Every text the hooks give a session of ``target`` that starts in a project with a rule of its own, on a machine
    whose brain raised an emergency and keeps a feed."""
    rules = home / "project" / ".claude" / "rules"
    rules.mkdir(parents=True, exist_ok=True)
    (rules / "one.md").write_text(RULE, encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(home / "project")], check=True, timeout=SECONDS)
    signal = home / "signal.md"
    signal.write_text(SIGNAL, encoding="utf-8")
    feed = home / ".agentihooks" / "brain-feed"
    feed.mkdir(parents=True, exist_ok=True)
    (feed / "arcs.md").write_text(FEED, encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "AGENTIHOOKS_TARGET": target,
        "AGENTIHOOKS_BASE_CHANNELS": "amygdala,brain",
        "AMYGDALA_ENABLED": "true",
        "AMYGDALA_SIGNAL_PATH": str(signal),
        "BRAIN_ENABLED": "true",
    }
    command = [sys.executable, "-c", SESSION, str(home / "project")]
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=SECONDS, check=True)
    return done.stdout


def silent() -> bool:
    """Whether each session gets the start text that stays and none of the removed text, and the project banner reaches
    a Codex session and its helper once each and Claude, which reads the rules itself, never."""
    with TemporaryDirectory() as folder, ThreadPoolExecutor(len(TARGETS)) as pool:
        texts = dict(zip(TARGETS, pool.map(told, [Path(folder) / target for target in TARGETS], TARGETS), strict=True))
    bannered = [texts[target].count(RULE) for target in TARGETS] == [BANNERS[target] for target in TARGETS]
    return bannered and all(KEPT in text and not any(gone in text for gone in REMOVED) for text in texts.values())
