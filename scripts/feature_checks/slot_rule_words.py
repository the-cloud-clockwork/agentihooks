"""Live check that the master role, the swarm master skill and the toolbelt skill a session loads state the slot rule."""

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
TEXTS = (
    "roles/master/CLAUDE.md",
    "roles/master/.claude/skills/swarm-master/SKILL.md",
    "skills/agentihooks-toolbelt/SKILL.md",
)
RETIRED = (
    r"(?i)reserved\s+for\s+\d+\s+live\s+masters?",
    r"\b70/60/50\b",
    r"(?i)workers\s+stop\s+at\s+\d+%\s+of\s+the\s+week(?!\s+left)",
    r"\breserved-closed:",
    r"(?i)\bstored\s+closure\b",
    r"(?i)\bworker\s+ceiling\b",
    r"(?i)\bfallback\s+auth\b",
    r"(?i)\btoken\s+fallback\b",
    r"(?i)\bauth[\s-]+fallback[\s-]+and[\s-]+move[\s-]+back\b",
    r"(?i)\bmasters?\s+prefers?\s+a\s+valid\b",
    r"(?i)\blaunches\s+on\s+token\s+routing\b",
    r"(?i)\bmaster\s+placed\s+on\s+a\s+token\s+route\b",
    r"(?i)\bseats?\s+route\s+on\s+subscription\b",
    r"(?i)\bfront\s+door,?\s+(?:also\s+)?takes\s+the\s+claude\s+ai\s+login\b",
    r"(?i)\bonly\s+the\s+front\s+door\s+seat\s+[^.|;]{0,40}takes\s+the\s+[^.|;]{0,30}login\b",
    r"(?i)\bpool\s+masters?\s+[^.|]{0,90}\b(?:never\s+takes?|do\s+not\s+receive|keep\s+their\s+routed)\b",
    r"(?i)\bbackend\s+master\s+[^.|]{0,90}\bnever\s+takes?\s+(?:it|the\s+login)\b",
    r"(?i)\bfive[\s-]+hour\s+(?:band|cap|floor|gate|limit)\b",
)


def stated(package: Path = PACKAGE) -> bool:
    """Whether each of the three texts states the slot rule with the values of the loaded code and no retired wording."""
    from scripts.routing import reservation

    facts = (
        "Every Claude master",
        "claude ai login",
        f"{reservation.WORKER_WEEK_LEFT:.0f}% of the week left",
        f"{reservation.MASTER_LEAVES:.0f}% of its week",
    )
    files = [package / name for name in TEXTS]
    texts = [" ".join(file.read_text(encoding="utf-8").split()) if file.is_file() else "" for file in files]
    return all(all(fact in text for fact in facts) for text in texts) and not any(
        re.search(pattern, text) for pattern in RETIRED for text in texts
    )
