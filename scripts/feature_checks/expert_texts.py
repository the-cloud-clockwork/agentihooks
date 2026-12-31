"""Live check that the package texts and the protections rule this session has loaded hold experts at high at most, two
in a swarm."""

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
SAID = {
    "manifestos/DEVELOPMENT-MANIFESTO.md": ("launches an expert at high at most",),
    "roles/master/.claude/rules/master-role.md": ("an expert at high at most", "at most two in a swarm"),
    "roles/master/.claude/skills/swarm-master/SKILL.md": ("experts run at high at most", "at most two in a swarm"),
    "skills/agentihooks-toolbelt/SKILL.md": ("experts run at high at most", "at most two in a swarm"),
    "skills/launch-troubleshooting-crew/SKILL.md": ("an expert at high at most", "at most two in a swarm"),
}
RULE = "rule/operator-protections"
ORDERED = ("all experts run at high at most", "At most two experts in a swarm")


def _holds(text: str, words: tuple[str, ...]) -> bool:
    joined = " ".join(text.split())
    return all(word in joined for word in words)


def bounded(package: Path = PACKAGE) -> bool:
    """Whether each text of the package and the loaded rule of the bundle hold their words."""
    from scripts.profiles import doctrine

    home = doctrine.session_home(os.environ)
    if home is None or not _holds(doctrine.texts(home).get(RULE, ""), ORDERED):
        return False
    return all(_holds((package / name).read_text(encoding="utf-8"), words) for name, words in SAID.items())
