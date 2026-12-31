"""The Session Root Cron of a quick swarm master: its one text, the reminders a master or the operator adds to it, kept
in the quick folder so a successor finds them, and the stamp of the durable seat cron a harness with no session cron
runs it as."""

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from scripts.quick import paths
from scripts.quick.layout import MASTER

NAME = "Session Root Cron"
EXPR = "*/30 * * * *"
EVERY_S = 1800
CHECKS = (
    "Check for crew members idle or unresponsive.",
    "Check for monitors stale or stuck.",
    "Every crew member that is not responsive for longer than one hour is replaced in place on its pane, with its "
    "handoff for the next agent.",
)
PROMPT = (
    f"{NAME} of this quick swarm master, every 30 minutes. "
    + " ".join(f"{number}. {check}" for number, check in enumerate(CHECKS, 1))
    + " The lines that follow this prompt hold the reminders added to this cron and what code measured of each crew "
    "member; when none follow, print them with the command agentihooks quick root-cron."
)
CALL = f'CronCreate with cron "{EXPR}", recurring true and this prompt, word for word: {PROMPT}'
DURABLE = "agentihooks quick root-cron --durable"
SESSION_HARNESSES = frozenset({"claude"})
DURABLE_FRESH_S = 2 * EVERY_S + 900
REMINDERS = "Reminders added to the {name}:"
NO_REMINDERS = 'No reminder is added to the {name}; add one with agentihooks quick root-cron add "<reminder>".'


def words(text: object) -> str:
    """The text as one line with single spaces, the form a prompt is compared and kept in."""
    return " ".join(str(text or "").split())


def named(fields: Mapping[str, object]) -> bool:
    """Whether a session cron is the Session Root Cron, word for word: its expression, recurring, its prompt."""
    return fields.get("cron") == EXPR and fields.get("recurring") is not False and words(fields.get("prompt")) == PROMPT


def fires(prompt: object) -> bool:
    """Whether a prompt is a firing of the Session Root Cron."""
    return words(prompt) == PROMPT


def file(folder: Path) -> Path:
    """The reminders of a quick swarm's Session Root Cron, one line each."""
    return folder / "root-cron.md"


def reminders(folder: Path) -> list[str]:
    """The reminders added to the cron of this quick swarm, in the order they were added."""
    lines = (words(line.strip().removeprefix("-")) for line in paths.read_text(file(folder)).splitlines())
    return [line for line in lines if line]


def _keep(folder: Path, lines: list[str]) -> list[str]:
    file(folder).write_text("".join(f"- {line}\n" for line in lines))
    return lines


def add(folder: Path, text: str) -> list[str]:
    """Add one reminder, once; the reminders after it."""
    line, kept = words(text), reminders(folder)
    if not line:
        raise ValueError("a reminder needs words")
    return kept if line in kept else _keep(folder, [*kept, line])


def remove(folder: Path, number: int) -> list[str]:
    """Remove the reminder with this number, counted from one; the reminders after it."""
    kept = reminders(folder)
    if not 1 <= number <= len(kept):
        raise ValueError(f"no reminder {number}: the cron holds {len(kept)}")
    return _keep(folder, kept[: number - 1] + kept[number:])


def lines(folder: Path) -> str:
    """What follows a firing: the reminders added to the cron of this quick swarm."""
    kept = reminders(folder)
    if not kept:
        return NO_REMINDERS.format(name=NAME)
    return "\n".join([REMINDERS.format(name=NAME), *(f"{number}. {line}" for number, line in enumerate(kept, 1))])


def following(folder: Path, now: float) -> str:
    """What follows a firing: the reminders added to the cron and what code measured of each crew member."""
    from scripts.quick import silence

    return f"{lines(folder)}\n{silence.lines(folder, now)}"


def _stamp(folder: Path, name: str) -> Path:
    return paths.seat_dir(folder, MASTER) / f"root-cron.{name}.at"


def _at(folder: Path, name: str) -> float:
    try:
        return float(_stamp(folder, name).read_text().strip() or 0)
    except (OSError, ValueError):
        return 0.0


def keep_fired(folder: Path, now: float) -> None:
    """Keep the time the cron of this quick swarm last fired at its master."""
    _stamp(folder, "fired").parent.mkdir(parents=True, exist_ok=True)
    _stamp(folder, "fired").write_text(str(now))


def fired_at(folder: Path) -> float:
    """When the cron last fired at the master; zero before its first firing."""
    return _at(folder, "fired")


def last(folder: Path) -> str:
    """One line on when the cron last fired at the master of this quick swarm."""
    at = fired_at(folder)
    if not at:
        return f"The {NAME} has not fired at this master yet."
    return f"Last firing of the {NAME}: {datetime.fromtimestamp(at, UTC):%Y-%m-%d %H:%M} UTC."


def keep_durable(folder: Path, now: float) -> None:
    """Keep the time the durable seat cron of the master was added or last fired."""
    _stamp(folder, "durable").parent.mkdir(parents=True, exist_ok=True)
    _stamp(folder, "durable").write_text(str(now))


def durable(folder: Path, now: float) -> bool:
    """Whether the master's durable seat cron runs: added or fired within two periods and a quarter of an hour."""
    kept = _at(folder, "durable")
    return kept > 0 and now - kept <= DURABLE_FRESH_S
