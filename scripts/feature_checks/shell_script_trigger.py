"""Live check that a rule triggered by a script is named before a shell runs that script, asked of the installed hooks in
a new process whose home holds only that rule. The commands are only read, never run."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
RULE = "ANTON-CORE-CI-MANIFESTO#2.2"
TRIGGER = "bash.argocd+bash.argocd_app.sh"
NAMED = {
    "bash scripts/argocd_app.sh --help": True,
    "sh scripts/argocd_app.sh --help": True,
    "bash scripts/other_app.sh --help": False,
}
PLAY = """
import sys
from scripts.feature_checks import shell_script_trigger

sys.exit(not shell_script_trigger.played())
"""


def write_home(home: Path) -> None:
    """A profile home whose only doctrine section is told by the Argo CD script."""
    section: dict[str, object] = {
        "digest": "Read the rule first.",
        "triggers": [TRIGGER],
        "enforcements": [],
        "assets": {},
    }
    (home / "doctrine").mkdir(parents=True)
    (home / "doctrine" / "index.json").write_text(json.dumps({"sidecar": {"sections": {RULE: section}}}))


def _names_rule(command: str) -> bool:
    from hooks.context import doctrine_triggers

    blocks = doctrine_triggers.blocks({"tool_input": {"command": command}}, "shell-script-trigger", "Bash")
    return any(RULE in text for _, text in blocks)


def played() -> bool:
    """Whether the hooks of this process name the rule for each command that runs its script, and for no other."""
    return {command: _names_rule(command) for command in NAMED} == NAMED


def named() -> bool:
    """Whether it holds in a new process that knows only the home with the rule."""
    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        write_home(home / ".claude")
        done = subprocess.run(
            [sys.executable, "-c", PLAY],
            cwd=ROOT,
            env={"HOME": str(home), "PATH": "", "CLAUDE_CONFIG_DIR": str(home / ".claude")},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0
