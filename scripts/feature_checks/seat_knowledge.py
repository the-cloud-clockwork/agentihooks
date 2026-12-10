"""Live check of the golden rules of seat knowledge on the installed build: the master role ships the golden rules
file with its four sections word for word under the operator's order, a successor's opening calls every inherited
decision a claim to verify, and so does each text a successor reads. It prints one line per part and never an
account or a credential."""

import hashlib
import sys
from pathlib import Path

from hooks.context import profile_chain
from scripts.handoff import transfers

GOLDEN = "roles/master/.claude/rules/golden-rules.md"
GOLDEN_SHA256 = "81ff2a3df4edbbed2899cfffb6d15d3697f520be1601f8268d80924da3b376b7"
FIRST_SECTION = "## What OpenRig does"
WARRANT = "these are golden rules and we must not forget them."
CLAIM = "a claim to verify against live evidence before you act on it, never an order to obey"
TEXTS = (
    ("handoff skill", "skills/handoff/SKILL.md"),
    ("take master skill", "skills/take-master/SKILL.md"),
    ("master loop skill", "roles/master/.claude/skills/swarm-master/SKILL.md"),
    ("master rule", "roles/master/.claude/rules/master-role.md"),
)
OPENINGS = (("seated", True), ("unseated", False))
SAMPLE = {"id": "sample", "next": "1. Read the inbox.", "handoff": "# Handoff v2"}
GOLDEN_HELD = "the master role holds the golden rules word for word under the operator's order"
GOLDEN_LOST = "FAIL: the master role lost or changed the golden rules: {path}"
OPENING_HELD = "the {kind} successor opening calls inherited decisions claims to verify"
OPENING_LOST = "FAIL: the {kind} successor opening no longer calls inherited decisions claims to verify"
TEXT_HELD = "the {part} calls an inherited decision a claim to verify"
TEXT_LOST = "FAIL: the {part} no longer calls an inherited decision a claim to verify: {path}"


def read(file: Path) -> str:
    """A packaged file's text, empty when the file is gone."""
    return file.read_bytes().decode() if file.is_file() else ""


def golden(package: Path) -> str:
    """The line for the golden rules file: held when the operator's order opens it and its sections match the pin."""
    opening, mark, sections = read(package / GOLDEN).partition(FIRST_SECTION)
    held = WARRANT in opening and hashlib.sha256((mark + sections).encode()).hexdigest() == GOLDEN_SHA256
    return GOLDEN_HELD if held else GOLDEN_LOST.format(path=GOLDEN)


def openings() -> list[str]:
    """One line per kind of successor opening the transfer priming builds for a handoff."""
    return [
        (
            OPENING_HELD if transfers.CLAIMS in transfers.priming("swarm", SAMPLE, seated=seated) else OPENING_LOST
        ).format(kind=kind)
        for kind, seated in OPENINGS
    ]


def texts(package: Path) -> list[str]:
    """One line per packaged text a successor reads."""
    return [
        TEXT_HELD.format(part=part)
        if CLAIM in " ".join(read(package / path).split())
        else TEXT_LOST.format(part=part, path=path)
        for part, path in TEXTS
    ]


def lines(package: Path) -> list[str]:
    """Every line of the check over the given package folder."""
    return [golden(package), *openings(), *texts(package)]


def main(package: Path | None = None) -> int:
    found = lines(profile_chain.PACKAGE_ROLES.parent if package is None else package)
    for line in found:
        print(line)
    return int(any(line.startswith("FAIL: ") for line in found))


if __name__ == "__main__":
    sys.exit(main())
