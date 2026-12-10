"""Live check of the golden rules of seat knowledge on the installed build: the master role ships the golden rules
file unchanged, title, operator's order and four sections, a successor's opening holds the confirmation command and
calls every inherited decision a claim to verify, and so does each text a successor reads: the named texts and every
other packaged text that names the confirmation command, bar a waiting list that only shrinks. It prints one line per
part and never an account or a credential."""

import hashlib
import sys
from pathlib import Path

from hooks.context import profile_chain
from scripts.handoff import transfers

GOLDEN = "roles/master/.claude/rules/golden-rules.md"
GOLDEN_SHA256 = "98b1544c150cc35c3b0cd92be3966a0da65e5d203ced50b3af10415eb66466e6"
CLAIM = "a claim to verify against live evidence before you act on it, never an order to obey"
TEXTS = (
    ("handoff skill", "skills/handoff/SKILL.md"),
    ("take master skill", "skills/take-master/SKILL.md"),
    ("master loop skill", "roles/master/.claude/skills/swarm-master/SKILL.md"),
    ("master rule", "roles/master/.claude/rules/master-role.md"),
    ("expert handoff skill", "roles/expert/.claude/skills/expert-handoff/SKILL.md"),
)
CONFIRMATION = "confirm-handoff"
WAITING = (
    "roles/cicd/.claude/skills/swarm-ci/SKILL.md",
    "roles/engineer/.claude/skills/swarm-engineer/SKILL.md",
    "roles/expert/.claude/rules/expert-role.md",
    "roles/expert/.claude/skills/swarm-expert/SKILL.md",
    "roles/planner/.claude/skills/swarm-planner/SKILL.md",
    "roles/reviewer/.claude/skills/swarm-reviewer/SKILL.md",
)
OPENINGS = (("seated", True), ("unseated", False))
SLUG = "swarm"
SAMPLE = {"id": "sample", "next": "1. Read the inbox.", "handoff": "# Handoff v2"}
COMMAND = "agentihooks swarm swarm confirm-handoff sample --next '1. Read the inbox.'"
GOLDEN_HELD = "the master role holds the golden rules word for word under the operator's order"
GOLDEN_LOST = "FAIL: the master role lost or changed the golden rules: {path}"
OPENING_HELD = "the {kind} successor opening calls inherited decisions claims to verify"
OPENING_LOST = "FAIL: the {kind} successor opening no longer calls inherited decisions claims to verify"
TEXT_HELD = "the {part} calls an inherited decision a claim to verify"
TEXT_LOST = "FAIL: the {part} no longer calls an inherited decision a claim to verify: {path}"
FOUND_HELD = "{path} names the confirmation command and calls an inherited decision a claim to verify"
FOUND_LOST = "FAIL: {path} names the confirmation command and does not call an inherited decision a claim to verify"
WAITING_HELD = "{path} names the confirmation command and waits for its claim sentence"
WAITING_DONE = "FAIL: {path} no longer waits for its claim sentence: take it off the waiting list"


def read(file: Path) -> str:
    """A packaged file's text, empty when the file is gone."""
    return file.read_bytes().decode() if file.is_file() else ""


def golden(package: Path) -> str:
    """The line for the golden rules file: held when the whole file, title, operator's order and sections, matches
    the pin."""
    held = hashlib.sha256(read(package / GOLDEN).encode()).hexdigest() == GOLDEN_SHA256
    return GOLDEN_HELD if held else GOLDEN_LOST.format(path=GOLDEN)


def opening(seated: bool) -> bool:
    """Whether the opening the transfer priming builds for one kind of successor holds the confirmation command and
    the claim wording, and carries the handoff text only for a successor with no seat brief to read it in."""
    text = transfers.priming(SLUG, SAMPLE, seated=seated)
    carried = SAMPLE["handoff"] in text
    return COMMAND in text and CLAIM in text and carried != seated


def openings() -> list[str]:
    """One line per kind of successor opening the transfer priming builds for a handoff."""
    return [(OPENING_HELD if opening(seated) else OPENING_LOST).format(kind=kind) for kind, seated in OPENINGS]


def claimed(package: Path, path: str) -> bool:
    """Whether a packaged text carries the claim wording, however its lines wrap."""
    return CLAIM in " ".join(read(package / path).split())


def named(package: Path) -> list[str]:
    """Every packaged Markdown text that names the confirmation command, as its path under the package, sorted."""
    return sorted(file.relative_to(package).as_posix() for file in package.rglob("*.md") if CONFIRMATION in read(file))


def texts(package: Path) -> list[str]:
    """One line per entry of TEXTS, the texts a successor reads that the order names."""
    return [(TEXT_HELD if claimed(package, path) else TEXT_LOST).format(part=part, path=path) for part, path in TEXTS]


def found(package: Path) -> list[str]:
    """One line per other packaged text that names the confirmation command and is not on the waiting list."""
    listed = {path for _, path in TEXTS} | set(WAITING)
    return [
        (FOUND_HELD if claimed(package, path) else FOUND_LOST).format(path=path)
        for path in named(package)
        if path not in listed
    ]


def waiting(package: Path) -> list[str]:
    """One line per text on the waiting list: it waits while it names the confirmation command without the claim, and
    fails once it carries the claim or stops naming the command, so the list only shrinks."""
    names = named(package)
    return [
        (WAITING_HELD if path in names and not claimed(package, path) else WAITING_DONE).format(path=path)
        for path in WAITING
    ]


def lines(package: Path) -> list[str]:
    """Every line of the check over the given package folder."""
    return [golden(package), *openings(), *texts(package), *found(package), *waiting(package)]


def main(package: Path | None = None) -> int:
    found = lines(profile_chain.PACKAGE_ROLES.parent if package is None else package)
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
