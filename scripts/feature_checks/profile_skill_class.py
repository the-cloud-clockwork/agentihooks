"""Live check that the home of a rendered profile carries a skill for writing profiles that names the agent class as
mandatory, with an example the class check accepts."""

import re
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import compiled_home

SKILL = "swarm-maker"
PLACES = ("doctrine/skills", "skills")
RULE = (
    "every ordinary profile requires its own `otel.agent_class` in `profile.yml`",
    "agentihub packages use `command.yml`",
    "`kind: overlay` and declare no class",
    "The agent still starts and counts under its swarm lane, else as `unclassified`.",
)
EXAMPLE = re.compile(r"```yaml\n(otel:\n.*?)```", re.DOTALL)


def told(home: Path) -> bool:
    """Whether the skill in the Claude home states the whole rule and its example is a manifest without a fault."""
    from hooks.context import agent_class

    files = (home / place / SKILL / "SKILL.md" for place in PLACES)
    text = next((file.read_text() for file in files if file.is_file()), "")
    example = EXAMPLE.search(text)
    if example is None or not all(part in " ".join(text.split()) for part in RULE):
        return False
    with TemporaryDirectory() as folder:
        manifest = Path(folder) / agent_class.MANIFEST
        manifest.write_text("name: bare\n")
        refused = agent_class.problem(manifest)
        manifest.write_text(example[1])
        return bool(refused) and not agent_class.problem(manifest)


def rendered() -> bool:
    """Whether the home a new process renders for a made up profile tells it."""
    with TemporaryDirectory() as folder:
        return told(compiled_home.rendered(Path(folder), True) / "claude")
