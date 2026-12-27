"""Live check that the master, planner, toolbelt and ledger texts a session loads say how swarm lanes are used."""

from pathlib import Path

from scripts.swarm import lane_settings

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
INTENT = next(key for key, lane in lane_settings.INTENTS.items() if lane == 2)
MOVE = "swarm_lane=2"
RULE = (
    "work parallel to the main order and different in scope",
    "work the main order holds that unblocks others",
    "never more than three",
    "the intent line first",
    f"{INTENT}=",
    "then move the phase",
    MOVE,
    "read the lanes",
    "status --json",
    "never move work to dodge an operator focus without his words",
)
COMMANDS = (f"{lane_settings.WEIGHTS}=", f"{INTENT}=", MOVE)
WORDS = {
    "roles/master/.claude/skills/swarm-master/SKILL.md": (
        *RULE,
        f"{lane_settings.WEIGHTS}={lane_settings.shown(list(lane_settings.DEFAULT_WEIGHTS))}",
    ),
    "roles/master/.claude/rules/master-role.md": RULE,
    "roles/planner/.claude/rules/planner-role.md": ("set no swarm lane",),
    "skills/agentihooks-toolbelt/SKILL.md": COMMANDS,
    "skills/swarm-ledger/SKILL.md": (*COMMANDS, "--swarm-lane 2"),
}


def missing(package: Path = PACKAGE) -> list[str]:
    """Each part of the lane rule a text no longer says, as its path and the words; a text that is gone misses all."""
    return [f"{name}: {part}" for name, parts in WORDS.items() for part in parts if part not in _said(package / name)]


def _said(file: Path) -> str:
    return " ".join(file.read_text(encoding="utf-8").split()).lower() if file.is_file() else ""


def stated() -> bool:
    return missing() == []
